"""Telegram Cleaner 5.2: трёхуровневый поиск действия против макета Web K (tests/mock_webk/index.html).

Макет повторяет то, что пользователь увидел в журнале: подписи пунктов содержат глифы иконок («<глиф>Leave Group»,
«Add to Folder<глиф>»), у ботов в меню есть «Block user» и «Clear history», а у личных чатов в шапке — «Delete Contact».
"""
import json

import pytest
from test_engine_mock import browser, decide, env, fast, run_queue, status  # noqa: F401  (фикстуры и помощники)

from tgcleaner.engine import scan_account
from tgcleaner.models import CT, IS


def journal(e):
    return [ev.data["text"] for ev in e.bus.history if ev.kind == "log"]


def pick(e, *types):
    """По одному чату каждого типа (не защищённому и не владельцу)."""
    chats = [c for c in e.store.chats(e.aid) if not c.protected and not c.owner]
    return [next(c for c in chats if c.type == t) for t in types]


def confirms(e):
    return [x for x in e.log() if x["result"] == "confirm"]


def stray_clicks(e):
    """Нажатия на любые пункты, кроме удаления и выхода (блокировка, очистка истории, архив…)."""
    return [x for x in e.log() if x["result"] == "menu-click"]


ALL = (CT.PERSONAL, CT.BOT, CT.GROUP, CT.CHANNEL)


# ------------------------------------------------------------------------------------------ регрессия 5.1.4
@pytest.mark.parametrize("flat", [False, True], ids=["glyph-span", "glyph-in-text"])
def test_icon_glyphs_in_menu_labels_do_not_break_cleanup(env, flat):
    e = env(n=20, archive=0)
    scan_account(e.ctx)
    e.mock("(f) => { window.__mock.cfg.flat = f; }", flat)
    decide(e)
    run_queue(e)
    items = e.store.queue_items(e.aid)
    assert items and all(it["status"] == IS.DONE for it in items), [(it["title"], it["status"], it["error"]) for it in items if it["status"] != IS.DONE]
    assert all(x["via"] == "context" for x in confirms(e))          # хватило контекстного меню (уровень 1)
    assert stray_clicks(e) == []                                    # ни «Block user», ни «Clear history», ни «Archive»
    assert not any("меню открытого чата" in t for t in journal(e))  # запасной путь не понадобился


def test_each_type_gets_its_own_action_and_confirm_flags(env):
    e = env(n=20, archive=0)
    scan_account(e.ctx)
    per, bot, grp, chn = pick(e, *ALL)
    decide(e, delete=lambda c: c.peer_id in (per.peer_id, bot.peer_id, grp.peer_id, chn.peer_id))
    run_queue(e)
    log = {x["id"]: x for x in confirms(e)}
    assert log[per.peer_id]["action"] == "delete_chat" and log[per.peer_id]["boxes"] == [True]
    assert log[bot.peer_id]["action"] == "delete_chat" and log[bot.peer_id]["boxes"] == [True]
    assert log[grp.peer_id]["action"] == "leave_group" and log[grp.peer_id]["boxes"] == []
    assert log[chn.peer_id]["action"] == "leave_channel" and log[chn.peer_id]["boxes"] == []
    assert stray_clicks(e) == []


def test_short_leave_and_delete_labels_accepted_for_known_types(env):
    e = env(n=20, archive=0)
    scan_account(e.ctx)
    e.mock("() => { window.__mock.cfg.shortLabels = true; }")
    decide(e)
    run_queue(e)
    items = e.store.queue_items(e.aid)
    assert items and all(it["status"] == IS.DONE for it in items), [(it["title"], it["error"]) for it in items if it["status"] != IS.DONE]


def test_russian_interface(env):
    e = env(n=20, archive=0)
    scan_account(e.ctx)
    e.mock("() => { window.__mock.cfg.lang = 'ru'; }")
    decide(e)
    run_queue(e)
    items = e.store.queue_items(e.aid)
    assert items and all(it["status"] == IS.DONE for it in items), [(it["title"], it["error"]) for it in items if it["status"] != IS.DONE]
    log = {x["id"]: x for x in confirms(e)}
    assert {x["action"] for x in log.values()} == {"delete_chat", "leave_group", "leave_channel"}


# ------------------------------------------------------------------------------------------ уровень 2
def test_header_menu_is_used_when_context_menu_has_no_action(env):
    e = env(n=20, archive=0)
    scan_account(e.ctx)
    victims = pick(e, *ALL)
    for c in victims:
        e.mock("(i) => window.__mock.cfg.ctxHide.push(i)", c.peer_id)
    decide(e, delete=lambda c: c.peer_id in {v.peer_id for v in victims})
    run_queue(e)
    for c in victims:
        assert status(e, c.peer_id) == IS.DONE and not e.has(c.peer_id), c.title
    done = {x["id"]: x for x in confirms(e)}
    assert all(done[c.peer_id]["via"] == "header" for c in victims)  # действие нажато в меню шапки чата
    assert stray_clicks(e) == []                                     # «Delete Contact», «Clear History», «Block user» не тронуты
    j = " ".join(journal(e))
    assert "ищу действие в меню открытого чата" in j and "чат открыт" in j and "пункт найден: меню открытого чата" in j
    assert not list(e.store.dirs["diagnostics"].glob("*"))           # при успехе диагностика не пишется


def test_header_menu_used_when_context_menu_does_not_open(env):
    e = env(n=10, archive=0)
    scan_account(e.ctx)
    (grp,) = pick(e, CT.GROUP)
    e.mock("(i) => window.__mock.cfg.noCtxMenu.push(i)", grp.peer_id)
    decide(e, delete=lambda c: c.peer_id == grp.peer_id)
    run_queue(e)
    assert status(e, grp.peer_id) == IS.DONE and confirms(e)[0]["via"] == "header"


def test_fallback_can_be_switched_off(env):
    e = env(n=10, archive=0)
    scan_account(e.ctx)
    (grp,) = pick(e, CT.GROUP)
    e.s.header_menu_fallback = False
    e.mock("(i) => window.__mock.cfg.ctxHide.push(i)", grp.peer_id)
    decide(e, delete=lambda c: c.peer_id == grp.peer_id)
    run_queue(e)
    assert status(e, grp.peer_id) == IS.ERROR and e.has(grp.peer_id) and confirms(e) == [] and e.mock("() => window.__mock.opened()") is None


def test_header_menu_of_wrong_chat_is_rejected(env):
    e = env(n=10, archive=0)
    scan_account(e.ctx)
    (grp,) = pick(e, CT.GROUP)
    e.mock("(i) => { const c = window.__mock.cfg; c.ctxHide.push(i); c.wrongOpen.push(i); }", grp.peer_id)  # шапка показывает чужой ID
    decide(e, delete=lambda c: c.peer_id == grp.peer_id)
    run_queue(e)
    assert status(e, grp.peer_id) == IS.ERROR and e.has(grp.peer_id)
    assert confirms(e) == [] and stray_clicks(e) == []
    assert "не удалось открыть выбранный чат" in e.store.queue_item(e.aid, grp.key)["error"].lower()


# ------------------------------------------------------------------------------------------ уровень 3
def test_diagnostics_are_saved_when_action_is_nowhere(env):
    e = env(n=10, archive=0)
    scan_account(e.ctx)
    (bot,) = pick(e, CT.BOT)
    e.mock("(i) => { const c = window.__mock.cfg; c.ctxHide.push(i); c.headerHide.push(i); }", bot.peer_id)
    decide(e, delete=lambda c: c.peer_id == bot.peer_id)
    run_queue(e)
    it = e.store.queue_item(e.aid, bot.key)
    assert it["status"] == IS.ERROR and e.has(bot.peer_id) and confirms(e) == [] and stray_clicks(e) == []
    assert "Диагностика сохранена" in it["error"] and "ни в контекстном меню, ни в меню чата" in it["error"]
    assert any("Диагностика сохранена" in t for t in journal(e))      # причина записана в журнал
    folder = e.store.dirs["diagnostics"]
    (jf,) = folder.glob("*.json")
    j = json.loads(jf.read_text(encoding="utf-8"))
    assert j["peer_id"] == bot.peer_id and j["queue_type"] == CT.BOT and j["live_type"] == CT.BOT
    l1, l2 = j["levels"]
    assert l1["level"] == 1 and l2["level"] == 2 and l1["menu_opened"] and l2["menu_opened"]
    labels1 = [i["text"] for i in l1["items"]]
    assert "Block user" in labels1 and "Clear history" in labels1 and "Archive" in labels1       # все пункты контекстного меню
    labels2 = [i["text"] for i in l2["items"]]
    assert "Delete Contact" not in labels2 and "Clear History" in labels2
    first = next(i for i in l1["items"] if i["text"] == "Open in new tab")
    assert first["glyphs"] == ["E9A1"] and first["raw"].startswith("{U+E9A1}") and first["attrs"]["class"].startswith("btn-menu-item")
    assert l1["container"]["cls"].startswith("btn-menu") and l1["targets"] == [str(bot.peer_id)]
    assert (folder / l1["html_file"]).read_text(encoding="utf-8").count("btn-menu-item") >= 9
    assert "{U+E9A1}" in (folder / l1["html_file"]).read_text(encoding="utf-8")
    for lv in (l1, l2):
        assert (folder / lv["screenshot_file"]).read_bytes()[:4] == b"\x89PNG"                  # снимок самого меню


def test_missing_header_button_is_reported_with_diagnostics(env):
    e = env(n=10, archive=0)
    scan_account(e.ctx)
    (chn,) = pick(e, CT.CHANNEL)
    e.mock("(i) => { const c = window.__mock.cfg; c.ctxHide.push(i); c.noHeaderButton = true; }", chn.peer_id)
    decide(e, delete=lambda c: c.peer_id == chn.peer_id)
    run_queue(e)
    it = e.store.queue_item(e.aid, chn.key)
    assert it["status"] == IS.ERROR and e.has(chn.peer_id) and confirms(e) == []
    assert "кнопка дополнительных действий" in it["error"] and list(e.store.dirs["diagnostics"].glob("*.json"))


# ------------------------------------------------------------------------------------------ запреты и тип
def test_delete_group_is_never_pressed_even_in_header_menu(env):
    e = env(n=10, archive=0)
    scan_account(e.ctx)
    (grp,) = pick(e, CT.GROUP)
    decide(e, delete=lambda c: c.peer_id == grp.peer_id)
    e.mock("(i) => { window.peerOf(i).owner = true; }", grp.peer_id)   # владелец: в меню только «Delete Group»
    run_queue(e)
    assert status(e, grp.peer_id) == IS.SKIPPED and e.has(grp.peer_id)
    assert confirms(e) == [] and [x for x in e.log() if x["result"] == "cancel"] == []


def test_actual_type_is_used_when_scan_is_stale_inside_same_class(env):
    """После скана Telegram отдаёт другой тип того же рода (канал → группа): действие выбирается по актуальному типу."""
    e = env(n=10, archive=0)
    scan_account(e.ctx)
    (chn,) = pick(e, CT.CHANNEL)
    decide(e, delete=lambda c: c.peer_id == chn.peer_id)
    e.mock("(i) => { window.peerOf(i).type = 'group'; }", chn.peer_id)   # в очереди «канал», в Web K уже «группа»
    run_queue(e)
    assert status(e, chn.peer_id) == IS.DONE and not e.has(chn.peer_id)
    assert confirms(e)[0]["action"] == "leave_group"
    assert any("тип уточнён" in t for t in journal(e))


def test_type_from_other_class_cancels_before_any_click(env):
    """В очереди «группа», а Web K сообщает «личный чат»: очередь устарела, до меню дело не доходит."""
    e = env(n=10, archive=0)
    scan_account(e.ctx)
    (grp,) = pick(e, CT.GROUP)
    decide(e, delete=lambda c: c.peer_id == grp.peer_id)
    e.mock("(i) => { window.peerOf(i).type = 'user'; }", grp.peer_id)
    run_queue(e)
    it = e.store.queue_item(e.aid, grp.key)
    assert it["status"] == IS.ERROR and "Тип диалога изменился" in it["error"] and e.has(grp.peer_id)
    assert e.log() == [] and not e.mock("() => window.__mock.menuOpen()")


def test_probe_type_without_internals_works_with_glyph_labels(env):
    e = env(n=20, archive=0, query="?internals=0")
    scan_account(e.ctx)
    by = {c.title: c for c in e.store.chats(e.aid)}
    assert by["Group 2"].type == CT.GROUP and by["Group 2"].type_source == "menu"
    assert by["Channel 3"].type == CT.CHANNEL
