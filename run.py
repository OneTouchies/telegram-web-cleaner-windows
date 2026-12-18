"""Запуск Telegram Cleaner 1.0.0.

Пользовательские данные по умолчанию хранятся отдельно от исходников:
%LOCALAPPDATA%\\TelegramCleaner (Windows). Путь можно переопределить через TGCLEANER_HOME.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path


def app_home() -> Path:
    """Return the per-user data directory, never the source checkout by default."""
    override = os.environ.get("TGCLEANER_HOME")
    if override:
        return Path(override).expanduser().resolve()

    if os.name == "nt":
        local_app_data = os.environ.get("LOCALAPPDATA")
        if local_app_data:
            return (Path(local_app_data) / "TelegramCleaner").resolve()
        return (Path.home() / "AppData" / "Local" / "TelegramCleaner").resolve()

    # The application targets Windows, but keep a sensible fallback for development.
    return (Path.home() / ".local" / "share" / "TelegramCleaner").resolve()


def main() -> int:
    home = app_home()
    home.mkdir(parents=True, exist_ok=True)
    try:
        from PySide6.QtWidgets import QApplication, QMessageBox
    except ImportError:
        print("Не установлен PySide6. Запустите install.bat или выполните: pip install -r requirements.txt")
        return 1
    from tgcleaner.events import EventBus
    from tgcleaner.gui.main_window import MainWindow
    from tgcleaner.orchestrator import Orchestrator
    from tgcleaner.store import Store

    app = QApplication(sys.argv)
    bus = EventBus(home / "logs")
    store = Store(home, bus)
    orch = Orchestrator(store, bus)
    win = MainWindow(store, bus, orch, home)
    win.show()
    from PySide6.QtCore import QTimer

    def first_run() -> None:
        from tgcleaner import legacy
        if not store.accounts and legacy.detect(None) is not None:
            r = QMessageBox.question(win, "Telegram Cleaner", "Найдены данные версии 4.19. Импортировать аккаунты (без повторного "
                                     "входа) и отметки «оставить»?")
            if r == QMessageBox.StandardButton.Yes:
                win.act_import_v4()
        win.check_recovery()

    QTimer.singleShot(400, first_run)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
