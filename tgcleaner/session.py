"""Браузер профиля: запуск Chrome через Playwright, проверка входа, готовности списка и личности аккаунта."""
from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Optional

from .events import EventBus, ProfileError, RunControl
from .settings import Settings
from .store import Store
from .webk import WebK
from .webk_js import JS_LIB

try:
    import psutil
except Exception:  # pragma: no cover
    psutil = None

LOCK_NAMES = ("SingletonLock", "SingletonCookie", "SingletonSocket", "lockfile")


def find_chrome(custom: str = "") -> Optional[str]:
    """Путь к установленному Chrome. None — использовать Chromium, который ставит Playwright."""
    if custom and custom.lower() != "bundled" and os.path.isfile(custom):
        return custom
    if custom.lower() == "bundled":
        return None
    cands = []
    for env in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
        base = os.environ.get(env)
        if base:
            cands.append(os.path.join(base, "Google", "Chrome", "Application", "chrome.exe"))
    cands += ["/usr/bin/google-chrome", "/usr/bin/google-chrome-stable",
              "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"]
    return next((c for c in cands if os.path.isfile(c)), None)


def _norm(p) -> str:
    return os.path.normcase(os.path.abspath(str(p)))


def profile_processes(profile_dir) -> list:
    """Процессы Chrome, которые сейчас используют этот профиль."""
    if psutil is None:
        return []
    target, out = _norm(profile_dir), []
    for p in psutil.process_iter(["pid", "cmdline"]):
        try:
            for a in p.info.get("cmdline") or []:
                if a.startswith("--user-data-dir=") and _norm(a.split("=", 1)[1].strip('"')) == target:
                    out.append(p)
                    break
        except Exception:
            continue
    return out


def restore_profile(profile_dir) -> str:
    """Закрывает зависшие окна Chrome этого профиля и убирает файлы блокировки. Данные входа не затрагиваются."""
    procs = profile_processes(profile_dir)
    for p in procs:
        try:
            p.terminate()
        except Exception:
            pass
    if procs and psutil is not None:
        _, alive = psutil.wait_procs(procs, timeout=4)
        for p in alive:
            try:
                p.kill()
            except Exception:
                pass
    removed = 0
    for n in LOCK_NAMES:
        f = Path(profile_dir) / n
        try:
            if f.exists() or f.is_symlink():
                f.unlink()
                removed += 1
        except OSError:
            pass
    return f"Закрыто процессов Chrome: {len(procs)}; убрано файлов блокировки: {removed}."


class BrowserSession:
    def __init__(self, store: Store, aid: str, settings: Settings, bus: EventBus, ctl: RunControl):
        self.store, self.aid, self.s, self.bus, self.ctl = store, aid, settings, bus, ctl
        self.pw = None
        self.bctx = None
        self.page = None
        self.wk: Optional[WebK] = None

    def say(self, text: str, level: str = "info") -> None:
        self.bus.log(f"Аккаунт {self.store.account_number(self.aid)} — {text}", self.aid, level)

    # ------------------------------------------------------------------ запуск
    def open(self) -> WebK:
        acc = self.store.get_account(self.aid)
        if acc is None:
            raise ProfileError("Аккаунт не найден в списке", restartable=False)
        prof = self.store.profile_path(acc)
        prof.mkdir(parents=True, exist_ok=True)
        procs = profile_processes(prof)
        if procs:
            raise ProfileError("Профиль уже открыт в другом окне Chrome (PID "
                               + ", ".join(str(p.pid) for p in procs[:3])
                               + "). Закройте его или нажмите «Восстановить профиль».", restartable=True)
        try:
            from playwright.sync_api import sync_playwright
        except Exception as e:
            raise ProfileError(f"Playwright не установлен: {e}", restartable=False)
        self.pw = sync_playwright().start()
        exe = find_chrome(self.s.chrome_path)
        kw: dict = dict(user_data_dir=str(prof), headless=bool(self.s.headless),
                        args=["--start-maximized", "--no-first-run", "--no-default-browser-check",
                              "--disable-blink-features=AutomationControlled"],
                        ignore_default_args=["--enable-automation"], accept_downloads=False)
        if exe:
            kw["executable_path"] = exe
        if self.s.viewport_w and self.s.viewport_h:
            kw["viewport"] = {"width": int(self.s.viewport_w), "height": int(self.s.viewport_h)}
        else:
            kw["no_viewport"] = True
        try:
            self.bctx = self.pw.chromium.launch_persistent_context(**kw)
        except Exception as e:
            self.close()
            hint = "" if exe else " Установите Google Chrome или выполните: python -m playwright install chromium"
            raise ProfileError(f"Не удалось запустить браузер: {str(e).splitlines()[0][:200]}.{hint}", restartable=True)
        try:
            self.bctx.add_init_script(JS_LIB)
            self.page = self.bctx.pages[0] if self.bctx.pages else self.bctx.new_page()
            self.page.goto(self.s.start_url, wait_until="domcontentloaded", timeout=60000)
        except Exception as e:
            self.close()
            raise ProfileError(f"Не удалось открыть Telegram Web: {str(e).splitlines()[0][:200]}", restartable=True)
        self.wk = WebK(self.page, self.s, self.ctl)
        self.say("профиль открыт, жду загрузки Telegram Web.")
        return self.wk

    def close(self) -> None:
        for obj, fn in ((self.bctx, "close"), (self.pw, "stop")):
            try:
                if obj is not None:
                    getattr(obj, fn)()
            except Exception:
                pass
        self.bctx = self.pw = self.page = None

    # ------------------------------------------------------------------ готовность и личность
    def wait_ready(self, allow_login: bool = True) -> dict:
        """ТЗ: подождать 15 с, затем проверить вход и готовность списка. Вход пользователь выполняет вручную."""
        wk, s = self.wk, self.s
        assert wk is not None
        wk.idle(s.startup_wait_sec)
        end = time.monotonic() + s.ready_timeout_sec
        notified, empty_since = False, None
        while True:
            self.ctl.checkpoint()
            try:
                st = wk.state()
            except ProfileError as e:
                if "закрыто" in e.reason:
                    raise
                st = {}
            if st.get("chats"):
                if st.get("rows", 0) > 0:
                    return st
                empty_since = empty_since or time.monotonic()
                if time.monotonic() - empty_since > 8:  # аккаунт без диалогов
                    return st
            elif st.get("auth"):
                if not allow_login or s.headless:
                    raise ProfileError("В профиле не выполнен вход в Telegram. Откройте профиль кнопкой «Открыть "
                                       "профиль» и войдите вручную.", restartable=False)
                if not notified:
                    notified = True
                    self.say("нужен вход: войдите в Telegram в открытом окне браузера (QR-код или номер телефона).",
                             "warn")
                    self.bus.emit("need_login", self.aid)
                    end = max(end, time.monotonic() + s.login_wait_sec)
            if time.monotonic() > end:
                diag = wk.diagnose()
                self.bus.log(f"диагностика страницы: {str(diag)[:900]}", self.aid, "warn")
                raise ProfileError("Список чатов не загрузился вовремя" if not notified else
                                   "Вход в Telegram не выполнен за отведённое время", restartable=True)
            wk.idle(1.0)

    def check_identity(self, st: dict, *, update: bool = True, required: bool = False) -> Optional[int]:
        """Профиль должен принадлежать тому же аккаунту Telegram, что и сохранённые отметки."""
        me = st.get("me")
        acc = self.store.get_account(self.aid)
        if not me or acc is None:
            if required:
                raise ProfileError(
                    "Не удалось подтвердить Telegram ID текущего аккаунта. Очистка заблокирована, "
                    "чтобы отметки одного профиля не применились к другому.", restartable=False
                )
            return None
        me = int(me)
        if acc.tg_user_id and int(acc.tg_user_id) != me:
            raise ProfileError(f"В профиле выполнен вход в другой аккаунт Telegram (id {me}, ожидался "
                               f"{acc.tg_user_id}). Работа остановлена, чтобы не применить чужие отметки.",
                               restartable=False)
        if update and (acc.tg_user_id != me or (st.get("meName") and acc.tg_name != st.get("meName"))):
            self.store.update_account(self.aid, tg_user_id=me, tg_name=st.get("meName") or acc.tg_name)
        return me
