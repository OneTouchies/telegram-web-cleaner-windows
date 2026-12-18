"""Логика распознавания меню v5.2 без браузера: глифы иконок, язык, выбор действия по типу, диагностика."""
import json

import pytest

from tgcleaner.classify import (choose_menu_action, forbidden_reason, item_labels, match_action, popup_title_ok)
from tgcleaner.diagnostics import save_menu_diagnostic
from tgcleaner.models import CT
from tgcleaner.settings import Settings
from tgcleaner.util import icon_codes, norm_text, strip_icons

G = "\ue9ac"      # глиф иконки tgico
G2 = "\ue9b1"


def items(*labels, **kw):
    return [{"text": t, **kw} for t in labels]


# --------------------------------------------------------------------------- корневая причина: глифы в подписях
@pytest.mark.parametrize("raw,clean", [
    (G + "Leave Group", "leave group"), ("Add to Folder" + G2, "add to folder"), (G + "Delete Chat", "delete chat"),
    ("  " + G + " Delete\u00a0Chat ", "delete chat"), ("Leave\u200b Group", "leave group"),
    ("\U000f0001Delete Chat", "delete chat"), ("Привет 😀", "привет 😀"),
])
def test_norm_text_drops_icon_glyphs(raw, clean):
    assert norm_text(raw) == clean


def test_strip_icons_and_codes():
    assert strip_icons(G + "Leave Group" + G2) == "Leave Group"
    assert icon_codes(G + "x" + G2) == ["E9AC", "E9B1"]
    assert icon_codes("Привет 😀") == []   # обычные символы и emoji — не иконки


def test_screenshot_menus_are_recognised():
    """Меню из журнала пользователя (v5.1.4 не находила в нём действие)."""
    group = items("Open in new tab", "Preview", "Select", "Mark as read", "Add to Folder" + G2, "Pin", "Unmute", "Archive", G + "Leave Group")
    c = choose_menu_action(group, CT.GROUP)
    assert c.ok and c.action == "leave_group" and c.entry["text"].endswith("Leave Group")
    bot = items("Open in new tab", "Preview", "Select", "Mark as unread", "Add to Folder" + G2, "Unpin", "Mute", "Archive",
                G + "Block user", G + "Clear history", G + "Delete Chat")
    c = choose_menu_action(bot, CT.BOT)
    assert c.ok and c.action == "delete_chat" and "Delete Chat" in c.entry["text"]


# --------------------------------------------------------------------------- действие строго по типу
@pytest.mark.parametrize("ctype,label,expected", [
    (CT.PERSONAL, "Delete Chat", "delete_chat"), (CT.BOT, "Delete Chat", "delete_chat"),
    (CT.GROUP, "Leave Group", "leave_group"), (CT.CHANNEL, "Leave Channel", "leave_channel"),
    (CT.GROUP, "Leave", "leave_group"), (CT.CHANNEL, "Leave", "leave_channel"), (CT.PERSONAL, "Delete", "delete_chat"),
    (CT.CHANNEL, "Delete and Leave", "leave_channel"), (CT.GROUP, "Delete and Leave", "leave_group"),
])
def test_required_action_by_type(ctype, label, expected):
    c = choose_menu_action(items("Mute", G + label), ctype)
    assert c.ok and c.action == expected


@pytest.mark.parametrize("ctype,label,problem", [
    (CT.GROUP, "Delete Group", "owner"), (CT.CHANNEL, "Delete Channel", "owner"),
    (CT.GROUP, "Delete Chat", "mismatch"), (CT.PERSONAL, "Leave Group", "mismatch"), (CT.CHANNEL, "Leave Group", "mismatch"),
    (CT.GROUP, "Delete", "none"), (CT.CHANNEL, "Delete", "none"),     # короткое «Delete» для групп не принимается
    (CT.UNKNOWN, "Delete Chat", "none"), (CT.SAVED, "Delete Chat", "none"),
])
def test_wrong_or_dangerous_actions_are_not_chosen(ctype, label, problem):
    c = choose_menu_action(items("Mute", G + label), ctype)
    assert not c.ok and c.problem == problem


def test_forbidden_items_never_become_the_action():
    junk = items(G + "Block user", G + "Clear history", G + "Delete Contact", "Archive", "Add to Folder", "Hide", "Report", "Unpin")
    for ct in (CT.PERSONAL, CT.BOT, CT.GROUP, CT.CHANNEL):
        c = choose_menu_action(junk, ct)
        assert not c.ok and c.problem == "none", ct
    assert forbidden_reason("Block user") == "блокировка"
    assert forbidden_reason(G + "Clear history") == "очистка истории"
    assert forbidden_reason("Delete Chat") == "" and forbidden_reason("Leave Group") == ""
    assert match_action("Delete Contact", CT.PERSONAL) is None and match_action("Clear history", CT.PERSONAL) is None


def test_disabled_items_are_ignored_and_labels_come_from_all_sources():
    assert not choose_menu_action([{"text": "Delete Chat", "disabled": True}], CT.PERSONAL).ok
    only_aria = [{"text": "", "aria": G + "Leave Channel", "title": ""}]
    assert item_labels(only_aria[0]) == ["Leave Channel"]
    assert choose_menu_action(only_aria, CT.CHANNEL).ok
    only_title = [{"text": G, "title": "Delete chat"}]
    assert choose_menu_action(only_title, CT.PERSONAL).ok


# --------------------------------------------------------------------------- языки
@pytest.mark.parametrize("label,ctype,action", [
    ("Удалить чат", CT.PERSONAL, "delete_chat"), ("Покинуть группу", CT.GROUP, "leave_group"),
    ("Выйти из группы", CT.GROUP, "leave_group"), ("Покинуть канал", CT.CHANNEL, "leave_channel"),
    ("Выйти из канала", CT.CHANNEL, "leave_channel"), ("Выйти", CT.GROUP, "leave_group"),
    ("Видалити чат", CT.BOT, "delete_chat"), ("Покинути групу", CT.GROUP, "leave_group"),
    ("Salir del grupo", CT.GROUP, "leave_group"), ("Chat löschen", CT.PERSONAL, "delete_chat"),
    ("Quitter le groupe", CT.GROUP, "leave_group"), ("Abbandona canale", CT.CHANNEL, "leave_channel"),
    ("Sair do canal", CT.CHANNEL, "leave_channel"),
])
def test_interface_languages(label, ctype, action):
    c = choose_menu_action(items(G + label), ctype)
    assert c.ok and c.action == action


def test_popup_titles_by_language():
    assert popup_title_ok("delete_chat", "Delete chat") and popup_title_ok("delete_chat", "Удалить чат")
    assert popup_title_ok("leave_group", "Покинуть группу") and popup_title_ok("leave_channel", "Leave channel")
    assert not popup_title_ok("leave_channel", "Leave group") and not popup_title_ok("delete_chat", "Leave group")


# --------------------------------------------------------------------------- диагностика (уровень 3)
def test_save_menu_diagnostic_files_and_pruning(tmp_path):
    dump = {"container": {"cls": "btn-menu"}, "items": [{"text": "Mute", "raw": "{U+E9A7}Mute", "glyphs": ["E9A7"], "attrs": {"class": "btn-menu-item"}}],
            "html": '<div class="btn-menu">{U+E9A7}Mute</div>', "targets": ["-100"]}
    probes = [{"level": 1, "where": "контекстное меню", "opened": True, "dump": dump, "shot": b"\x89PNG\r\n\x1a\nxx", "recognised": []},
              {"level": 2, "where": "меню чата", "opened": False, "error": "кнопка меню в шапке не найдена"}]
    name = save_menu_diagnostic(tmp_path / "diagnostics", account_no=3, pid=-1001234, title="Чат", queue_type="group",
                                live_type="group", reason="тест", probes=probes, keep=2)
    assert name and name.startswith("diagnostics/")
    folder = tmp_path / "diagnostics"
    j = json.loads((folder / name.split("/")[1]).read_text(encoding="utf-8"))
    assert j["peer_id"] == -1001234 and j["reason"] == "тест" and len(j["levels"]) == 2
    assert j["levels"][0]["items"][0]["glyphs"] == ["E9A7"] and j["levels"][1]["error"]
    assert (folder / j["levels"][0]["html_file"]).read_text(encoding="utf-8").startswith("<div")
    assert (folder / j["levels"][0]["screenshot_file"]).read_bytes().startswith(b"\x89PNG")
    for _ in range(3):   # хранится не больше keep отчётов, старые уходят вместе со снимками
        save_menu_diagnostic(folder, account_no=3, pid=-1001234, title="x", queue_type="group", live_type="group",
                             reason="r", probes=probes, keep=2)
    assert len(list(folder.glob("*.json"))) == 2
    assert len(list(folder.glob("*_L1.png"))) == 2


def test_settings_new_fields_defaults():
    s = Settings.from_dict({"diagnostics_keep": 1})
    assert s.header_menu_fallback is True and s.diagnostics_keep == 5
