"""Шина событий (ядро -> интерфейс) и управление ходом работы (СТОП / ПАУЗА / ПРОПУСТИТЬ / ПЕРЕЗАПУСК)."""
from __future__ import annotations

import queue
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .util import clean_unicode, clock


@dataclass
class Event:
    kind: str
    account_id: str | None = None
    data: dict = field(default_factory=dict)
    ts: float = field(default_factory=time.time)


class EventBus:
    """Потокобезопасная очередь событий. Интерфейс забирает их таймером, тесты могут подписаться напрямую."""

    def __init__(self, log_dir: str | Path | None = None):
        self._q: "queue.Queue[Event]" = queue.Queue()
        self._subs: list[Callable[[Event], None]] = []
        self._log_dir = Path(log_dir) if log_dir else None
        self._log_lock = threading.Lock()
        self.history: list[Event] = []  # последние события для тестов и диагностики
        self.keep_history = False

    def subscribe(self, fn: Callable[[Event], None]) -> None:
        self._subs.append(fn)

    def emit(self, kind: str, account_id: str | None = None, **data) -> Event:
        ev = Event(kind, account_id, data)
        self._q.put(ev)
        if self.keep_history:
            self.history.append(ev)
        for fn in list(self._subs):
            try:
                fn(ev)
            except Exception:
                pass
        return ev

    def log(self, text: str, account_id: str | None = None, level: str = "info") -> None:
        text = clean_unicode(str(text))
        line = f"[{clock()}] {text}"
        self.emit("log", account_id, text=text, line=line, level=level)
        if self._log_dir:
            name = (account_id or "app") + ".log"
            try:
                with self._log_lock:
                    self._log_dir.mkdir(parents=True, exist_ok=True)
                    with (self._log_dir / name).open("a", encoding="utf-8") as f:
                        f.write(line + "\n")
            except OSError:
                pass

    def drain(self, limit: int = 400) -> list[Event]:
        out = []
        for _ in range(limit):
            try:
                out.append(self._q.get_nowait())
            except queue.Empty:
                break
        return out


class StopRequested(Exception):
    """Пользователь остановил работу."""


class RestartProfile(Exception):
    """Нужно закрыть браузер профиля и открыть его заново."""


class ProfileError(Exception):
    """Ошибка уровня профиля: работа с аккаунтом не может продолжаться без решения пользователя."""

    def __init__(self, reason: str, *, restartable: bool = True):
        super().__init__(reason)
        self.reason = reason
        self.restartable = restartable


class OpAborted(Exception):
    """Операция с одним диалогом прервана безопасно (ничего не удалено)."""

    def __init__(self, reason: str, *, status: str = "error"):
        super().__init__(reason)
        self.reason = reason
        self.status = status


class RunControl:
    """Флаги управления. checkpoint() вызывается в безопасных точках рабочего цикла."""

    def __init__(self) -> None:
        self._stop = threading.Event()
        self._force = threading.Event()
        self._run = threading.Event()
        self._run.set()
        self._skip = threading.Event()
        self._restart = threading.Event()
        self.pause_reason = ""

    def reset(self) -> None:
        self._stop.clear()
        self._force.clear()
        self._run.set()
        self._skip.clear()
        self._restart.clear()
        self.pause_reason = ""

    # --- команды из интерфейса ---
    def request_stop(self, force: bool = False) -> None:
        self._stop.set()
        if force:
            self._force.set()
        self._run.set()  # снимаем паузу, чтобы цикл мог завершиться

    def pause(self, reason: str = "") -> None:
        self.pause_reason = reason
        self._run.clear()

    def resume(self) -> None:
        self.pause_reason = ""
        self._run.set()

    def request_skip(self) -> None:
        self._skip.set()

    def take_skip(self) -> bool:
        if self._skip.is_set():
            self._skip.clear()
            return True
        return False

    def request_restart(self) -> None:
        self._restart.set()
        self._run.set()

    @property
    def paused(self) -> bool:
        return not self._run.is_set()

    @property
    def stopping(self) -> bool:
        return self._stop.is_set()

    # --- вызывается рабочим потоком ---
    def checkpoint(self, soft: bool = True) -> None:
        """soft=True: реагирует на СТОП и ПАУЗУ. soft=False: только на жёсткую остановку (середина операции)."""
        if self._force.is_set() or (soft and self._stop.is_set()):
            raise StopRequested()
        if soft:
            while not self._run.is_set():
                if self._force.is_set() or self._stop.is_set():
                    raise StopRequested()
                if self._restart.is_set():
                    break
                time.sleep(0.1)
            if self._restart.is_set():
                self._restart.clear()
                raise RestartProfile()

    def sleep(self, sec: float, soft: bool = True) -> None:
        end = time.monotonic() + max(0.0, sec)
        while True:
            self.checkpoint(soft)
            left = end - time.monotonic()
            if left <= 0:
                return
            time.sleep(min(0.1, left))
