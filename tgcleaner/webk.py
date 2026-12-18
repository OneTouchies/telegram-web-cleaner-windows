"""Работа со страницей Telegram Web K через Playwright (синхронный API, один поток на браузер)."""
from __future__ import annotations

import re
import time
from typing import Any, Callable, Optional

from .classify import ARCHIVE_ITEM_RX, CANCEL_RX
from .events import ProfileError, RunControl
from .settings import Settings
from .util import clean_unicode, norm_text
from .webk_js import JS_LIB, LIB_VERSION

try:
    from playwright.sync_api import Error as PwError
except Exception:  # pragma: no cover - playwright не установлен
    class PwError(Exception):  # type: ignore
        pass

_ALL_TAB_RX = re.compile(r"^(all|all chats|все|все чаты)\b", re.I)


class WebK:
    def __init__(self, page, settings: Settings, ctl: RunControl):
        self.page = page
        self.s = settings
        self.ctl = ctl

    # ------------------------------------------------------------------ мост с JS
    def _guard(self, fn: Callable[[], Any], retries: int = 3):
        last: Exception | None = None
        for _ in range(retries):
            try:
                return fn()
            except PwError as e:
                low = str(e).lower()
                if "closed" in low and ("target" in low or "browser" in low or "context" in low or "page" in low):
                    raise ProfileError("Окно браузера закрыто", restartable=True)
                last = e
                time.sleep(0.4)  # навигация или перезагрузка страницы — подождать и повторить
        raise ProfileError(f"Страница не отвечает: {str(last)[:200]}", restartable=True)

    def ensure_lib(self) -> None:
        ok = self._guard(lambda: self.page.evaluate(f"() => !!(window.__tcw && window.__tcw.v === {LIB_VERSION})"))
        if not ok:
            self._guard(lambda: self.page.evaluate(JS_LIB))

    def call(self, fn: str, arg: Any = None) -> Any:
        expr = "([fn, arg]) => (window.__tcw ? window.__tcw[fn](arg) : {__nolib: true})"
        r = self._guard(lambda: self.page.evaluate(expr, [fn, arg]))
        if isinstance(r, dict) and r.get("__nolib"):
            self._guard(lambda: self.page.evaluate(JS_LIB))
            r = self._guard(lambda: self.page.evaluate(expr, [fn, arg]))
        return clean_unicode(r)

    # ------------------------------------------------------------------ ожидания
    def idle(self, sec: float, soft: bool = True) -> None:
        end = time.monotonic() + max(0.0, sec)
        while True:
            self.ctl.checkpoint(soft)
            left = end - time.monotonic()
            if left <= 0:
                return
            self._guard(lambda: self.page.wait_for_timeout(int(min(0.25, left) * 1000)))

    def wait_for(self, fn: Callable[[], Any], timeout: float, interval: float = 0.15, soft: bool = False) -> Any:
        end = time.monotonic() + timeout
        while True:
            self.ctl.checkpoint(soft)
            v = fn()
            if v:
                return v
            if time.monotonic() >= end:
                return None
            self.idle(interval, soft=False)

    # ------------------------------------------------------------------ чтение страницы
    def state(self) -> dict:
        return self.call("state") or {}

    def snapshot(self, types: bool = False, visible: bool = False) -> dict:
        return self.call("snapshot", {"types": bool(types), "visible": bool(visible)}) or {}

    def locate(self, pid) -> dict:
        return self.call("locate", {"pid": str(pid)}) or {"count": 0}

    def peer_presence(self, pid, lst: str) -> dict:
        return self.call("peerPresence", {"pid": str(pid), "list": str(lst)}) or {"ready": False, "count": None}

    def scroll(self, to=None, by=None) -> dict:
        arg: dict = {}
        if to is not None:
            arg["to"] = to
        if by is not None:
            arg["by"] = by
        return self.call("scroll", arg) or {"ok": False}

    def menu(self) -> dict:
        return self.call("menu") or {"open": False, "items": [], "targets": []}

    def menu_dump(self) -> dict:
        """Полное описание открытого меню для диагностики: пункты, атрибуты, компактный DOM."""
        return self.call("menuDump") or {}

    def chat_state(self) -> dict:
        """Какой чат сейчас открыт (peer id из шапки чата, запасной вариант — активная строка списка)."""
        return self.call("chatState") or {}

    def header_button(self) -> Optional[dict]:
        """Кнопка дополнительных действий в шапке открытого чата."""
        return self.call("headerButton")

    def peer_info(self, pid) -> dict:
        return self.call("peer", {"pid": str(pid)}) or {}

    def popup(self) -> dict:
        return self.call("popup") or {"open": False}

    def folders(self) -> dict:
        return self.call("folders") or {"tabs": []}

    def rect_of(self, sel: str, skip_popup: bool = True) -> Optional[dict]:
        return self.call("rectOf", {"sel": sel, "skipPopup": skip_popup})

    def diagnose(self) -> dict:
        try:
            return self.call("diagnose") or {}
        except ProfileError:
            raise
        except Exception as e:  # диагностика не должна ломать работу
            return {"error": str(e)[:200]}

    # ------------------------------------------------------------------ LIVE-подсветка (ошибки не прерывают работу)
    def live(self, **kw) -> None:
        try:
            self.call("live", kw)
        except ProfileError:
            raise
        except Exception:
            pass

    def live_off(self) -> None:
        self.live(off=True)

    # ------------------------------------------------------------------ мышь и клавиатура
    def click(self, pt: dict, right: bool = False) -> None:
        x, y = float(pt["x"]), float(pt["y"])
        self._guard(lambda: self.page.mouse.move(x, y, steps=4))
        self._guard(lambda: self.page.mouse.click(x, y, button="right" if right else "left", delay=40))

    def press(self, key: str) -> None:
        self._guard(lambda: self.page.keyboard.press(key))

    # ------------------------------------------------------------------ меню и окна
    def close_menu(self) -> bool:
        for _ in range(3):
            if not self.menu().get("open"):
                return True
            self.press("Escape")
            self.idle(0.3, soft=False)
        return not self.menu().get("open")

    def cancel_popup(self) -> bool:
        for _ in range(3):
            p = self.popup()
            if not p.get("open"):
                return True
            btn = next((b for b in p.get("buttons", []) if CANCEL_RX.match(norm_text(b.get("text", "")))), None)
            if btn:
                self.click(btn["pt"])
            else:
                self.press("Escape")
            self.idle(0.4, soft=False)
        return not self.popup().get("open")

    def open_chat(self, pid, pt: dict, timeout: float = 6.0) -> Optional[dict]:
        """Открывает диалог обычным щелчком по его строке. Возвращает состояние чата, только если открыт именно pid."""
        pid_s = str(pid)
        self.click(pt)

        def opened():
            st = self.chat_state()
            return st if st.get("peer") == pid_s and not st.get("conflict") else None
        return self.wait_for(opened, timeout, interval=0.2)

    def menu_screenshot(self, dump: dict) -> Optional[bytes]:
        """Снимок самого меню (с небольшим полем). None — снимок сделать не удалось, это не ошибка."""
        try:
            c = (dump or {}).get("container") or {}
            r = c.get("rect")
            vw, vh = float(c.get("vw") or 0), float(c.get("vh") or 0)
            if not r or r.get("w", 0) <= 0 or r.get("h", 0) <= 0:
                return self._guard(lambda: self.page.screenshot(type="png"))
            pad = 6.0
            x, y = max(0.0, r["x"] - pad), max(0.0, r["y"] - pad)
            w, h = r["w"] + 2 * pad, r["h"] + 2 * pad
            if vw:
                w = min(w, vw - x)
            if vh:
                h = min(h, vh - y)
            if w <= 1 or h <= 1:
                return None
            clip = {"x": x, "y": y, "width": w, "height": h}
            return self._guard(lambda: self.page.screenshot(type="png", clip=clip))
        except ProfileError:
            raise
        except Exception:
            return None

    def dismiss_all(self) -> None:
        """Привести страницу в чистое состояние: закрыть меню и окна, чтобы следующий шаг не попал не туда."""
        self.close_menu()
        self.cancel_popup()

    # ------------------------------------------------------------------ списки: основной, папка «Все», архив
    def ensure_all_folder(self) -> None:
        tabs = self.folders().get("tabs", [])
        if len(tabs) > 1 and not tabs[0].get("active") and _ALL_TAB_RX.match(norm_text(tabs[0].get("text", ""))):
            self.click(tabs[0]["pt"])
            self.idle(1.0, soft=False)

    def open_archive(self) -> bool:
        """Открывает вкладку «Архив». False — архива нет (пуст или скрыт и недоступен)."""
        if self.snapshot().get("mode") == "archive":
            return True
        self.scroll(to="top")
        self.idle(0.5, soft=False)
        ar = self.snapshot().get("archiveRow")
        if ar and ar.get("inView"):
            self.click(ar["pt"])
            if self.wait_for(lambda: self.snapshot().get("mode") == "archive", 6):
                self.idle(1.2, soft=False)
                return True
        btn = self.rect_of(".sidebar-tools-button")  # запасной путь: меню-гамбургер → «Archived Chats»
        if btn:
            self.click(btn["pt"])
            m = self.wait_for(lambda: (lambda mm: mm if mm.get("open") else None)(self.menu()), 3)
            if m:
                it = next((i for i in m["items"] if ARCHIVE_ITEM_RX.match(norm_text(i["text"]))), None)
                if it:
                    self.click(it["pt"])
                    if self.wait_for(lambda: self.snapshot().get("mode") == "archive", 6):
                        self.idle(1.2, soft=False)
                        return True
                self.close_menu()
        return False

    def close_archive(self) -> bool:
        if self.snapshot().get("mode") != "archive":
            return True
        b = self.rect_of("#chats-archived-container .sidebar-close-button", skip_popup=False)
        if b:
            self.click(b["pt"])
        else:
            self.press("Escape")
        ok = bool(self.wait_for(lambda: self.snapshot().get("mode") == "main", 6))
        self.idle(1.0, soft=False)  # основной список перерисовывается после закрытия архива
        return ok


def row_at(rows: list[dict], y: float) -> Optional[dict]:
    """Строка списка, внутри которой лежит координата y (слот)."""
    for r in rows:
        rc = r["rect"]
        if rc["y"] <= y < rc["y"] + rc["h"]:
            return r
    return None
