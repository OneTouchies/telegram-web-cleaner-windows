"""Настройки программы (data/settings.json)."""
from __future__ import annotations

from dataclasses import asdict, dataclass, fields
from pathlib import Path

from .util import atomic_write_json, read_json


@dataclass
class Settings:
    # --- ожидания и интервалы (секунды) ---
    startup_wait_sec: float = 15.0        # ТЗ: подождать 15 секунд для загрузки Telegram
    ready_timeout_sec: float = 60.0       # сколько ещё ждать готовности списка после стартовой паузы
    login_wait_sec: float = 300.0         # сколько ждать ручного входа в аккаунт
    poll_interval_sec: float = 3.0        # ТЗ: после удаления снова читать ту же область через 3 с
    skip_interval_sec: float = 3.0        # ТЗ: после сохранённой строки перейти к следующему слоту и перечитать через 3 с
    action_delay_sec: float = 1.0         # дополнительная пауза между разрушающими действиями
    menu_timeout_sec: float = 5.0
    popup_timeout_sec: float = 6.0
    disappear_timeout_sec: float = 12.0   # сколько ждать исчезновения строки после подтверждения
    disappear_recheck_sec: float = 9.0    # повторная проверка, если строка ещё на месте
    scan_scroll_pause_sec: float = 0.5
    scan_dwell_ms: int = 60               # задержка подсветки каждой найденной строки при сканировании
    # --- логика очистки ---
    max_passes: int = 3                   # максимум проходов по одному списку
    max_consecutive_errors: int = 3       # после стольких ошибок подряд профиль останавливается
    require_delete_for_both: bool = True  # личные чаты: без «Also delete for» не удалять
    allow_owner_leave: bool = False       # устаревшее поле v5.0; в v5.1 Delete Group/Channel всегда запрещены
    strict_popup_title_check: bool = True # название чата должно быть в тексте окна подтверждения
    probe_types_if_needed: bool = True    # если Web K не отдаёт тип, определять по контекстному меню
    header_menu_fallback: bool = True     # v5.2: если в контекстном меню нет нужного пункта — искать его в меню шапки открытого чата
    diagnostics_keep: int = 100           # v5.2: сколько отчётов диагностики меню хранить в папке diagnostics
    rescan_before_cleanup: bool = True    # перед очисткой аккаунта заново сканировать списки
    verify_after_cleanup: bool = True     # после очистки проверить списки ещё раз
    include_undecided_default: bool = False
    pause_between_accounts: bool = False
    on_profile_error: str = "ask"         # ask | stop | skip
    # --- браузер ---
    start_url: str = "https://web.telegram.org/k/"
    chrome_path: str = ""
    headless: bool = False
    viewport_w: int = 0                   # 0 = развернуть окно
    viewport_h: int = 0
    # --- интерфейс ---
    theme: str = "dark"
    backups_keep: int = 20

    @classmethod
    def from_dict(cls, d: dict | None) -> "Settings":
        s = cls()
        for f in fields(cls):
            if d and f.name in d:
                try:
                    setattr(s, f.name, type(getattr(s, f.name))(d[f.name]))
                except (TypeError, ValueError):
                    pass
        s.clamp()
        return s

    def clamp(self) -> None:
        def c(name, lo, hi):
            setattr(self, name, max(lo, min(hi, getattr(self, name))))
        c("startup_wait_sec", 0, 120)
        c("ready_timeout_sec", 5, 600)
        c("login_wait_sec", 10, 3600)
        c("poll_interval_sec", 3.0, 30)
        c("skip_interval_sec", 3.0, 30)
        c("action_delay_sec", 0, 30)
        c("menu_timeout_sec", 1, 30)
        c("popup_timeout_sec", 1, 30)
        c("disappear_timeout_sec", 2, 120)
        c("disappear_recheck_sec", 0, 120)
        c("scan_scroll_pause_sec", 0.1, 5)
        c("scan_dwell_ms", 0, 2000)
        c("max_passes", 1, 10)
        c("max_consecutive_errors", 1, 50)
        c("backups_keep", 1, 200)
        c("diagnostics_keep", 5, 1000)
        # v5.1 never permits Delete Group/Delete Channel, even if an old config enabled it.
        self.allow_owner_leave = False
        self.rescan_before_cleanup = True  # default preflight; the explicit per-run fast mode may bypass it
        self.require_delete_for_both = True  # личный чат без Also delete for всегда пропускается
        if self.on_profile_error not in ("ask", "stop", "skip"):
            self.on_profile_error = "ask"
        if self.theme not in ("dark", "light"):
            self.theme = "dark"

    @classmethod
    def load(cls, path: str | Path) -> "Settings":
        return cls.from_dict(read_json(path, {}))

    def save(self, path: str | Path) -> None:
        self.clamp()
        atomic_write_json(path, asdict(self))

    def to_dict(self) -> dict:
        return asdict(self)
