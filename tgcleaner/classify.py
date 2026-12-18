"""Определение типа диалога и сопоставление пунктов меню / окон подтверждения Telegram Web K.

Тексты интерфейса сверены с lang.ts Telegram Web K: 'Delete Chat', 'Leave Group', 'Leave Channel',
'Delete Group', 'Delete Channel', 'Also delete for %s'. Английский и русский покрыты полнее всего; остальные языки
добавлены по памяти и на живом клиенте не проверялись (неверная фраза просто не совпадёт — это безопасно).

Подписи в меню Web K содержат глифы иконочного шрифта (область Private Use) — norm_text их убирает, поэтому
«<глиф>Leave Group» читается как «leave group».
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

from .models import CT
from .util import norm_text, strip_icons

SERVICE_PEER_IDS = {777000, 489000, 1271266957}  # Telegram, Verification Codes, Replies


def _rx(*pats: str) -> list[re.Pattern]:
    return [re.compile(p, re.I) for p in pats]


# --------------------------------------------------------------------------------------------- подписи по языкам
# Ключи: delete_chat / leave_group / leave_channel / delete_group / delete_channel — полные подписи пунктов меню (и
# заголовков окон подтверждения); leave_any / delete_any — короткие «Leave» / «Delete», допустимые только при
# надёжно известном типе диалога.
LANG_PHRASES: dict[str, dict[str, list[str]]] = {
    "en": {
        "delete_chat": ["delete chat", "delete conversation", "remove chat"],
        "leave_group": ["leave group", "leave this group", "exit group", "delete and leave"],
        "leave_channel": ["leave channel", "leave this channel", "exit channel"],
        "delete_group": ["delete group", "delete this group"],
        "delete_channel": ["delete channel", "delete this channel"],
        "leave_any": ["leave", "delete and leave"], "delete_any": ["delete", "remove"],
    },
    "ru": {
        "delete_chat": ["удалить чат", "удалить диалог", "удалить переписку", "удалить беседу"],
        "leave_group": ["покинуть группу", "выйти из группы", "удалить и покинуть"],
        "leave_channel": ["покинуть канал", "выйти из канала"],
        "delete_group": ["удалить группу"], "delete_channel": ["удалить канал"],
        "leave_any": ["выйти", "покинуть", "удалить и покинуть"], "delete_any": ["удалить"],
    },
    "uk": {
        "delete_chat": ["видалити чат", "видалити розмову", "видалити діалог"],
        "leave_group": ["покинути групу", "вийти з групи"],
        "leave_channel": ["покинути канал", "вийти з каналу"],
        "delete_group": ["видалити групу"], "delete_channel": ["видалити канал"],
        "leave_any": ["вийти", "покинути"], "delete_any": ["видалити"],
    },
    "es": {
        "delete_chat": ["eliminar chat", "borrar chat", "eliminar conversación"],
        "leave_group": ["salir del grupo", "abandonar grupo", "abandonar el grupo"],
        "leave_channel": ["salir del canal", "abandonar canal", "abandonar el canal"],
        "delete_group": ["eliminar grupo", "borrar grupo"], "delete_channel": ["eliminar canal", "borrar canal"],
        "leave_any": ["salir", "abandonar"], "delete_any": ["eliminar", "borrar"],
    },
    "de": {
        "delete_chat": ["chat löschen", "unterhaltung löschen"],
        "leave_group": ["gruppe verlassen"], "leave_channel": ["kanal verlassen"],
        "delete_group": ["gruppe löschen"], "delete_channel": ["kanal löschen"],
        "leave_any": ["verlassen"], "delete_any": ["löschen"],
    },
    "fr": {
        "delete_chat": ["supprimer la discussion", "supprimer le chat", "supprimer la conversation"],
        "leave_group": ["quitter le groupe", "quitter groupe"],
        "leave_channel": ["quitter le canal", "quitter la chaîne", "quitter canal"],
        "delete_group": ["supprimer le groupe"], "delete_channel": ["supprimer le canal", "supprimer la chaîne"],
        "leave_any": ["quitter"], "delete_any": ["supprimer"],
    },
    "it": {
        "delete_chat": ["elimina chat", "elimina la chat", "cancella chat"],
        "leave_group": ["abbandona gruppo", "abbandona il gruppo", "esci dal gruppo"],
        "leave_channel": ["abbandona canale", "abbandona il canale", "esci dal canale"],
        "delete_group": ["elimina gruppo", "elimina il gruppo"], "delete_channel": ["elimina canale", "elimina il canale"],
        "leave_any": ["abbandona", "esci"], "delete_any": ["elimina", "cancella"],
    },
    "pt": {
        "delete_chat": ["excluir conversa", "apagar conversa", "excluir chat", "apagar chat"],
        "leave_group": ["sair do grupo"], "leave_channel": ["sair do canal"],
        "delete_group": ["excluir grupo", "apagar grupo"], "delete_channel": ["excluir canal", "apagar canal"],
        "leave_any": ["sair"], "delete_any": ["excluir", "apagar"],
    },
    "tr": {
        "delete_chat": ["sohbeti sil"], "leave_group": ["gruptan ayrıl"], "leave_channel": ["kanaldan ayrıl"],
        "delete_group": ["grubu sil"], "delete_channel": ["kanalı sil"],
        "leave_any": ["ayrıl"], "delete_any": ["sil"],
    },
}
_FULL_KEYS = ("delete_chat", "leave_group", "leave_channel", "delete_group", "delete_channel")


def _phrase_rx(phrases: list[str], full: bool) -> list[re.Pattern]:
    out = []
    for ph in phrases:
        body = r"\s+".join(re.escape(w) for w in norm_text(ph).split())
        out.append(re.compile(f"^{body}$" if full else body, re.I))
    return out


def _collect(key: str) -> list[str]:
    seen: list[str] = []
    for lang in LANG_PHRASES.values():
        for ph in lang.get(key, []):
            if ph not in seen:
                seen.append(ph)
    return seen


ACTION_PATTERNS = {k: _phrase_rx(_collect(k), True) for k in _FULL_KEYS}
LEAVE_ANY = set(map(norm_text, _collect("leave_any")))
DELETE_ANY = set(map(norm_text, _collect("delete_any")))
# Заголовок окна подтверждения: подпись пункта может стоять внутри более длинного заголовка
POPUP_TITLE_RX = {
    "delete_chat": re.compile("|".join(r"\s+".join(map(re.escape, norm_text(p).split())) for p in _collect("delete_chat"))),
    "leave_group": re.compile("|".join(r"\s+".join(map(re.escape, norm_text(p).split()))
                                       for p in _collect("leave_group") + _collect("delete_group"))),
    "leave_channel": re.compile("|".join(r"\s+".join(map(re.escape, norm_text(p).split()))
                                         for p in _collect("leave_channel") + _collect("delete_channel"))),
}
POPUP_TITLE_RX["delete_group"] = POPUP_TITLE_RX["leave_group"]
POPUP_TITLE_RX["delete_channel"] = POPUP_TITLE_RX["leave_channel"]

OWNER_ACTIONS = {"delete_group", "delete_channel"}
ACTION_LABEL = {
    "delete_chat": "Удаление чата у обеих сторон",
    "leave_group": "Выход из группы",
    "leave_channel": "Выход из канала",
    "delete_group": "Выход из группы (вы владелец)",
    "delete_channel": "Выход из канала (вы владелец)",
}
# Что нужно сделать с диалогом данного типа (ТЗ 5.2, раздел 4): действие выбирается исключительно по типу
REQUIRED_ACTION = {CT.PERSONAL: "delete_chat", CT.BOT: "delete_chat", CT.GROUP: "leave_group", CT.CHANNEL: "leave_channel"}

CHECK_ALSO = _rx(r"^also delete for\b", r"^также удалить для\b", r"^удалить также для\b", r"^также удалить\b",
                 r"^також видалити для\b", r"^eliminar también para\b", r"^borrar también para\b", r"^auch für .+ löschen",
                 r"^supprimer aussi pour\b", r"^supprimer également pour\b", r"^elimina anche per\b",
                 r"^excluir também para\b", r"^apagar também para\b")
CHECK_FORALL = _rx(r"\bfor all (members|subscribers)\b", r"\bfor everyone\b", r"для всех", r"для всіх")
CANCEL_RX = re.compile(r"^(cancel|отмена|скасувати|cancelar|abbrechen|annuler|annulla|iptal)$", re.I)
ARCHIVE_ITEM_RX = re.compile(r"^(archived chats|архив(ированные чаты)?|архівовані чати)$", re.I)

# Пункты, которые ни при каких условиях нельзя нажимать вместо удаления/выхода (ТЗ 5.2, раздел 4).
FORBIDDEN_LABELS = [
    (re.compile(r"\b(block|unblock|заблокировать|разблокировать|заблокувати)\b"), "блокировка"),
    (re.compile(r"clear (history|chat)|очистить (историю|чат)|очистити (історію|чат)"), "очистка истории"),
    (re.compile(r"(delete|remove|удалить|видалити) (contact|контакт)"), "удаление контакта"),
    (re.compile(r"\b(report|пожаловаться|поскаржитися)\b"), "жалоба"),
    (re.compile(r"\b(archive|unarchive|архив|архивировать|разархивировать|архівувати)\b"), "архивация"),
    (re.compile(r"\b(folder|папк\w*)\b"), "папки"),
    (re.compile(r"\b(hide|скрыть|приховати)\b"), "скрытие"),
]


def forbidden_reason(label: str) -> str:
    t = norm_text(label)
    for rx, why in FORBIDDEN_LABELS:
        if rx.search(t):
            return why
    return ""


def match_action(text: str, expected_type: Optional[str] = None) -> Optional[str]:
    """Распознаёт только однозначные действия; короткие подписи трактует по типу очереди."""
    t = norm_text(text)
    for action, pats in ACTION_PATTERNS.items():
        if any(p.fullmatch(t) for p in pats):
            # «Delete and Leave» относится и к группам, и к каналам: решает надёжно известный тип
            if action == "leave_group" and expected_type == CT.CHANNEL and t in LEAVE_ANY:
                return "leave_channel"
            return action
    # В некоторых локализациях/сборках Telegram пункт отображается просто как Leave / Delete.
    # Это допустимо только при известном ожидаемом типе строки; далее остаётся проверка popup.
    if t in LEAVE_ANY:
        if expected_type == CT.GROUP:
            return "leave_group"
        if expected_type == CT.CHANNEL:
            return "leave_channel"
    if t in DELETE_ANY and expected_type in (CT.PERSONAL, CT.BOT):
        return "delete_chat"
    return None


def popup_title_ok(action: str, title: str) -> bool:
    return bool(POPUP_TITLE_RX[action].search(norm_text(title)))


def item_labels(it: dict) -> list[str]:
    """Все возможные подписи пункта меню без иконок: видимый текст, aria-label, title, data-text."""
    out: list[str] = []
    cands = [it.get("text"), it.get("aria"), it.get("title"), (it.get("data") or {}).get("text") if isinstance(it.get("data"), dict) else None]
    for c in cands:
        c = strip_icons(c)
        if c and c not in out:
            out.append(c)
    return out


@dataclass
class MenuChoice:
    entry: Optional[dict] = None       # выбранный пункт меню
    action: str = ""                   # его действие (одно из ACTION_PATTERNS)
    problem: str = ""                  # "" | none | owner | mismatch
    seen: list[tuple[str, str]] = field(default_factory=list)   # (подпись, действие) для всех распознанных пунктов

    @property
    def ok(self) -> bool:
        return self.entry is not None


def choose_menu_action(items: list[dict], ctype: str) -> MenuChoice:
    """Выбирает в меню единственно допустимое действие для типа диалога.

    ok       — найден нужный пункт (Delete Chat для личных чатов и ботов, Leave Group/Channel для групп и каналов);
    owner    — доступны только Delete Group/Delete Channel (удаление сообщества, запрещено);
    mismatch — меню предлагает действие другого типа диалога;
    none     — подходящих пунктов нет (повод открыть меню из шапки чата или сохранить диагностику).
    Блокировка, очистка истории, архив, папки и т.п. никогда не распознаются как действие.
    """
    wanted = REQUIRED_ACTION.get(ctype)
    res = MenuChoice()
    if not wanted:
        res.problem = "none"
        return res
    for it in items:
        if it.get("disabled"):
            continue
        for lab in item_labels(it):
            a = match_action(lab, ctype)
            if a:
                res.seen.append((lab, a))
                if a == wanted and not forbidden_reason(lab) and res.entry is None:
                    res.entry, res.action = it, a
                break
    if res.entry:
        return res
    acts = {a for _, a in res.seen}
    res.problem = "owner" if acts & OWNER_ACTIONS else ("mismatch" if acts else "none")
    return res


def is_also_checkbox(label: str) -> bool:
    t = norm_text(label)
    return any(p.search(t) for p in CHECK_ALSO)


def is_forall_checkbox(label: str) -> bool:
    t = norm_text(label)
    return any(p.search(t) for p in CHECK_FORALL)


def action_matches_type(action: str, ctype: str) -> bool:
    if ctype in (CT.PERSONAL, CT.BOT):
        return action == "delete_chat"
    # Delete Group / Delete Channel can remove a community for everyone.
    # This application only supports leaving the current account.
    if ctype == CT.GROUP:
        return action == "leave_group"
    if ctype == CT.CHANNEL:
        return action == "leave_channel"
    return False


def type_from_action(action: str, peer_id: Optional[int]) -> str:
    if action == "delete_chat":
        return CT.PERSONAL if (peer_id is None or peer_id > 0) else CT.UNKNOWN
    if action in ("leave_group", "delete_group"):
        return CT.GROUP
    if action in ("leave_channel", "delete_channel"):
        return CT.CHANNEL
    return CT.UNKNOWN


def classify_peer(peer_id: Optional[int], info: Optional[dict], me_id: Optional[int]) -> dict:
    """Тип диалога. info — данные из внутреннего кэша Web K (apiManagerProxy.getPeer) или None."""
    out = {"type": CT.UNKNOWN, "subtype": "", "owner": False, "source": "", "username": "", "protected": False}
    if peer_id is None:
        return out
    if me_id and peer_id == me_id:
        out.update(type=CT.SAVED, source="peer_id", protected=True, subtype="saved")
        return out
    if peer_id in SERVICE_PEER_IDS:
        out.update(type=CT.SERVICE, source="peer_id", protected=True, subtype="service")
        return out
    if info:
        t = info.get("t") or ""
        out["username"] = info.get("username") or ""
        out["source"] = "internal"
        if t in ("user", "userEmpty"):
            out["type"] = CT.BOT if info.get("bot") else CT.PERSONAL
            out["subtype"] = "deleted" if info.get("deleted") else ("bot" if info.get("bot") else "user")
            return out
        if t in ("chat", "chatForbidden", "chatEmpty"):
            out.update(type=CT.GROUP, subtype="basic_group", owner=bool(info.get("creator")))
            return out
        if t in ("channel", "channelForbidden"):
            out["owner"] = bool(info.get("creator"))
            if info.get("broadcast"):
                out.update(type=CT.CHANNEL, subtype="broadcast")
            else:
                out.update(type=CT.GROUP, subtype="forum" if info.get("forum") else "supergroup")
            return out
    # Внутренний кэш недоступен: тип только по знаку peer id
    out["source"] = "peer_id"
    if peer_id > 0:
        out.update(type=CT.PERSONAL, subtype="user_or_bot")
    else:
        out.update(type=CT.UNKNOWN, subtype="group_or_channel")
    return out
