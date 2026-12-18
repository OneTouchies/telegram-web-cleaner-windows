"""Модели данных: аккаунт, запись о диалоге, справочники подписей."""
from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass, field, fields
from typing import Optional


class LK:  # список
    MAIN = "main"
    ARCHIVE = "archive"


class CT:  # тип диалога
    PERSONAL = "personal"
    BOT = "bot"
    GROUP = "group"
    CHANNEL = "channel"
    SAVED = "saved"       # «Избранное» — защищено
    SERVICE = "service"   # служебные аккаунты Telegram — защищены
    UNKNOWN = "unknown"


class IS:  # статус пункта очереди
    PENDING = "pending"
    PROCESSING = "processing"
    DONE = "done"
    ERROR = "error"
    SKIPPED = "skipped"
    NOT_FOUND = "not_found"
    DRY_OK = "dry_ok"


LIST_LABEL = {LK.MAIN: "Основные", LK.ARCHIVE: "Архив"}
TYPE_LABEL = {
    CT.PERSONAL: "Личный", CT.BOT: "Бот", CT.GROUP: "Группа", CT.CHANNEL: "Канал",
    CT.SAVED: "Избранное", CT.SERVICE: "Служебный", CT.UNKNOWN: "Неизвестно",
}
ITEM_LABEL = {
    IS.PENDING: "В очереди", IS.PROCESSING: "Обрабатывается", IS.DONE: "Обработан",
    IS.ERROR: "Ошибка", IS.SKIPPED: "Пропущен", IS.NOT_FOUND: "Не найден",
    IS.DRY_OK: "Проверен (без удаления)",
}
# Итог для статистики: что именно сделано с типом диалога
DONE_LABEL = {CT.PERSONAL: "Удалён чат", CT.BOT: "Удалён чат с ботом", CT.GROUP: "Покинута группа", CT.CHANNEL: "Покинут канал"}

STAGES = [
    "Подготовка", "Строка найдена", "Контекстное меню открыто", "Тип действия определён",
    "Окно подтверждения найдено", "Действие подтверждено", "Telegram обновил список",
    "Исходный диалог исчез", "Операция завершена",
]


def make_key(peer_id: Optional[int], lst: str, title: str) -> str:
    if peer_id is not None:
        return f"p{peer_id}"
    return "w" + hashlib.sha1(f"{lst}|{title}".encode("utf-8")).hexdigest()[:12]


def _from_dict(cls, d: dict):
    names = {f.name for f in fields(cls)}
    return cls(**{k: v for k, v in (d or {}).items() if k in names})


@dataclass
class Account:
    id: str
    name: str
    profile_dir: str = ""          # относительный путь от корня программы или абсолютный (для профилей v4.19)
    tg_user_id: Optional[int] = None
    tg_name: str = ""
    enabled: bool = True
    order: int = 0
    created: str = ""
    last_scan: str = ""
    legacy_id: str = ""

    @classmethod
    def from_dict(cls, d: dict) -> "Account":
        return _from_dict(cls, d)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class ChatRecord:
    key: str
    peer_id: Optional[int]
    list: str
    type: str = CT.UNKNOWN
    title: str = ""
    preview: str = ""
    subtype: str = ""              # basic_group | supergroup | broadcast | forum | deleted | user_or_bot
    username: str = ""
    owner: bool = False            # вы создатель группы/канала
    type_source: str = ""          # internal | peer_id | menu
    identity: str = "peer"         # peer — есть уникальный ID; weak — только по названию (не удаляется)
    protected: bool = False
    pinned: bool = False
    muted: bool = False
    first_seen: str = ""
    last_seen: str = ""
    scan_no: int = 0
    note: str = ""

    @classmethod
    def from_dict(cls, d: dict) -> "ChatRecord":
        return _from_dict(cls, d)

    def to_dict(self) -> dict:
        return asdict(self)
