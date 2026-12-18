"""Тесты ядра без браузера: хранилище, очередь, классификация, восстановление, отчёты, импорт v4.19."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from tgcleaner import legacy, plan, reports
from tgcleaner.classify import action_matches_type, classify_peer, is_also_checkbox, match_action
from tgcleaner.events import ProfileError, RunControl, StopRequested
from tgcleaner.models import CT, IS, ChatRecord, make_key
from tgcleaner.store import Store


def mk(store, aid, pid, title, ctype=CT.PERSONAL, lst="main", owner=False, preview="", scan_no=1):
    rec = ChatRecord(key=make_key(pid, lst, title), peer_id=pid, list=lst, type=ctype, title=title,
                     preview=preview, owner=owner, type_source="internal", scan_no=scan_no)
    store.upsert_chat(aid, rec)
    return rec


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "home")
    acc = s.add_account("Первый")
    baseline = s.begin_scan(acc.id)
    s.end_list_scan(acc.id, "main", 0, True, True)
    s.end_list_scan(acc.id, "archive", 0, True, False)
    s.finish_scan(acc.id, baseline)
    return s


def test_classify_peer():
    assert classify_peer(5, {"t": "user", "bot": True}, 1)["type"] == CT.BOT
    assert classify_peer(5, {"t": "user"}, 1)["type"] == CT.PERSONAL
    assert classify_peer(-7, {"t": "chat"}, 1)["type"] == CT.GROUP
    assert classify_peer(-7, {"t": "channel", "broadcast": True}, 1)["type"] == CT.CHANNEL
    sg = classify_peer(-7, {"t": "channel", "megagroup": True, "creator": True}, 1)
    assert sg["type"] == CT.GROUP and sg["owner"] is True
    assert classify_peer(1, None, 1)["type"] == CT.SAVED
    assert classify_peer(777000, None, 1)["type"] == CT.SERVICE
    # внутренний кэш недоступен: минус => неизвестно, плюс => личный/бот
    assert classify_peer(-9, None, 1)["type"] == CT.UNKNOWN
    assert classify_peer(9, None, 1)["type"] == CT.PERSONAL


def test_menu_and_popup_matching():
    assert match_action("Delete Chat") == "delete_chat"
    assert match_action("  leave   group ") == "leave_group"
    assert match_action("Leave Channel") == "leave_channel"
    assert match_action("Удалить чат") == "delete_chat"
    assert match_action("Покинуть канал") == "leave_channel"
    assert match_action("Delete Group") == "delete_group"
    assert match_action("Delete") == None
    assert match_action("Leave", CT.GROUP) == "leave_group"
    assert match_action("Leave", CT.CHANNEL) == "leave_channel"
    assert match_action("Выйти из канала") == "leave_channel"
    assert match_action("Выйти из группы") == "leave_group"
    assert match_action("Mark as unread", CT.CHANNEL) is None
    assert is_also_checkbox("Also delete for John") and is_also_checkbox("Также удалить для Ивана")
    assert not is_also_checkbox("Delete for all members")
    assert action_matches_type("delete_chat", CT.BOT) and not action_matches_type("leave_group", CT.PERSONAL)
    assert action_matches_type("leave_channel", CT.CHANNEL) and not action_matches_type("delete_channel", CT.CHANNEL)
    assert not action_matches_type("delete_group", CT.GROUP)


def test_keep_never_enters_queue_and_review_rules(store):
    aid = "account_01"
    a = mk(store, aid, 10, "Keep me")
    b = mk(store, aid, 11, "Delete me")
    c = mk(store, aid, 12, "Undecided")
    sys_chat = mk(store, aid, 777000, "Telegram", CT.SERVICE)
    sys_chat.protected = True
    owner = mk(store, aid, -5, "My group", CT.GROUP, owner=True)
    unk = mk(store, aid, -6, "Mystery", CT.UNKNOWN)
    weak = ChatRecord(key=make_key(None, "main", "NoId"), peer_id=None, list="main", type=CT.PERSONAL,
                      title="NoId", identity="weak", scan_no=1)
    store.upsert_chat(aid, weak)
    store.set_decisions(aid, [a.key], "keep")
    store.set_decisions(aid, [b.key, owner.key, unk.key, weak.key, sys_chat.key], "delete")

    q = plan.build_run(store, [aid])
    keys = {it["key"] for it in q["accounts"][aid]["items"]}
    assert keys == {b.key}                       # только явное «удалить» и только допустимое
    q2 = plan.build_run(store, [aid], include_undecided=True)
    keys2 = {it["key"] for it in q2["accounts"][aid]["items"]}
    assert keys2 == {b.key, c.key}               # нерешённые включаются только по запросу
    assert a.key not in keys2 and weak.key not in keys2 and unk.key not in keys2 and owner.key not in keys2

    store.settings.allow_owner_leave = True  # legacy setting is ignored
    assert owner.key not in {it["key"] for it in plan.build_run(store, [aid])["accounts"][aid]["items"]}


def test_states_and_preview(store):
    aid = "account_01"
    a, b, c = mk(store, aid, 1, "A"), mk(store, aid, 2, "B"), mk(store, aid, 3, "C", CT.CHANNEL)
    store.set_decisions(aid, [a.key], "keep")
    store.set_decisions(aid, [b.key], "delete")
    assert plan.chat_state(store, aid, a)[0] == "kept"
    assert plan.chat_state(store, aid, b)[0] == "queued"
    assert plan.chat_state(store, aid, c)[0] == "review"
    pv = plan.preview(store, [aid])
    assert pv["total"]["kept"] == 1 and pv["total"]["to_delete"] == 1 and pv["total"]["review"] == 1
    pv2 = plan.preview(store, [aid], include_undecided=True)
    assert pv2["total"]["to_delete"] == 2


def test_persistence_roundtrip_and_keep_marks_survive_restart(tmp_path):
    s = Store(tmp_path / "h")
    acc = s.add_account("X")
    r = mk(s, acc.id, 42, "Persist")
    s.set_decisions(acc.id, [r.key], "keep")
    s.flush_chats(force=True)
    s2 = Store(tmp_path / "h")
    assert s2.accounts[0].name == "X"
    assert s2.decision(acc.id, r.key) == "keep"
    assert s2.get_chat(acc.id, r.key).title == "Persist"


def test_ten_accounts_limit(tmp_path):
    s = Store(tmp_path / "h")
    for i in range(10):
        s.add_account(f"A{i}")
    assert len(s.accounts) == 10 and len({a.id for a in s.accounts}) == 10
    with pytest.raises(ValueError):
        s.add_account("11th")
    assert (tmp_path / "h" / "profiles" / "account_10").is_dir()


def test_toggle_keep_during_run_drops_pending_item(store):
    aid = "account_01"
    b = mk(store, aid, 2, "B")
    store.set_decisions(aid, [b.key], "delete")
    store.set_queue(plan.build_run(store, [aid]))
    assert store.queue_item(aid, b.key)["status"] == IS.PENDING
    store.update_item(aid, b.key, status=IS.PROCESSING)
    store.set_decisions(aid, [b.key], "keep")           # транзакция уже начата
    assert store.queue_item(aid, b.key)["status"] == IS.PROCESSING  # worker re-checks before confirm


def test_crash_recovery_does_not_repeat_confirmed_items(store, tmp_path):
    aid = "account_01"
    recs = [mk(store, aid, i, f"C{i}") for i in range(1, 5)]
    store.set_decisions(aid, [r.key for r in recs], "delete")
    q = plan.build_run(store, [aid])
    q["state"] = "running"
    items = q["accounts"][aid]["items"]
    items[0]["status"] = IS.DONE
    items[1]["status"] = IS.PROCESSING                  # «умерли» посреди операции
    store.set_queue(q)
    s2 = Store(store.home)                              # перезапуск программы
    rec = plan.needs_recovery(s2)
    assert rec and rec["remaining"] == 3
    plan.prepare_resume(s2)
    items2 = s2.queue_items(aid)
    assert items2[0]["status"] == IS.DONE               # подтверждённое не повторяется
    assert items2[1]["status"] == IS.PENDING and items2[1]["verify"] is True   # сначала проверка, потом решение


def test_only_errors_requeue(store):
    aid = "account_01"
    a, b = mk(store, aid, 1, "A"), mk(store, aid, 2, "B")
    store.set_decisions(aid, [a.key, b.key], "delete")
    q = plan.build_run(store, [aid])
    q["accounts"][aid]["items"][0].update(status=IS.ERROR, error="x", attempts=1)
    q["accounts"][aid]["items"][1].update(status=IS.DONE)
    store.set_queue(q)
    q2 = plan.build_run(store, [aid], only_errors=True)
    its = q2["accounts"][aid]["items"]
    assert [i["key"] for i in its] == [a.key] and its[0]["attempts"] == 1


def test_stats(store):
    aid = "account_01"
    recs = [mk(store, aid, 1, "p"), mk(store, aid, 2, "b", CT.BOT), mk(store, aid, -3, "g", CT.GROUP),
            mk(store, aid, -4, "c", CT.CHANNEL), mk(store, aid, 5, "e"), mk(store, aid, 6, "s"), mk(store, aid, 7, "k")]
    store.set_decisions(aid, [recs[-1].key], "keep")
    store.set_decisions(aid, [r.key for r in recs[:-1]], "delete")
    q = plan.build_run(store, [aid])
    for it, st in zip(q["accounts"][aid]["items"], [IS.DONE, IS.DONE, IS.DONE, IS.DONE, IS.ERROR, IS.SKIPPED]):
        it["status"] = st
    store.set_queue(q)
    st = plan.account_stats(store, aid)
    assert (st["deleted_personal"], st["deleted_bots"], st["left_groups"], st["left_channels"]) == (1, 1, 1, 1)
    assert st["errors"] == 1 and st["skipped"] == 1 and st["kept"] == 1 and st["found"] == 7


def test_reports_export(store, tmp_path):
    aid = "account_01"
    r = mk(store, aid, 1, "Привет; мир", preview="line")
    store.set_decisions(aid, [r.key], "keep")
    store.log_history({"run_id": None, "account_id": aid, "title": "x", "result": "done", "action": "delete_chat"})
    for fmt, fn in reports.EXPORTERS.items():
        p = fn(store, [aid], tmp_path / f"r.{fmt}")
        assert p.exists() and p.stat().st_size > 20
    data = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))
    assert data["accounts"][0]["chats"][0]["state"] == "Сохранён"
    assert "Привет" in (tmp_path / "r.csv").read_text(encoding="utf-8-sig")


def test_legacy_import_keeps_profiles_in_place_and_maps_hints(tmp_path):
    root = tmp_path / "TelegramCleanerWeb"
    (root / "profiles" / "p1_Main").mkdir(parents=True)
    (root / "accounts.json").write_text(json.dumps([{"id": "p1", "name": "Main", "folder": "p1_Main"}]), encoding="utf-8")
    (root / "scan_results.json").write_text(json.dumps({"p1": [
        {"key": "k1", "folder": "Основные", "title": "Мама", "preview": "привет"},
        {"key": "k2", "folder": "Архив", "title": "Dup", "preview": "a"}]}), encoding="utf-8")
    (root / "keep_state.json").write_text(json.dumps({"p1|k1": True, "p1|k2": True}), encoding="utf-8")
    s = Store(tmp_path / "new")
    rep = legacy.import_v4(s, root)
    assert rep["accounts"] == 1 and rep["hints"] == 2
    acc = s.accounts[0]
    assert s.profile_path(acc) == (root / "profiles" / "p1_Main").resolve()
    # после сканирования: «Мама» одна — переносится; «Dup» встретился дважды — решение за пользователем
    m = mk(s, acc.id, 100, "Мама")
    d1, d2 = mk(s, acc.id, 101, "Dup", lst="archive"), mk(s, acc.id, 102, "dup", lst="archive")
    assert plan.apply_legacy_hints(s, acc.id) == 1
    assert s.decision(acc.id, m.key) == "keep" and s.decision(acc.id, d1.key) is None and s.decision(acc.id, d2.key) is None


def test_run_control_stop_and_pause():
    ctl = RunControl()
    ctl.checkpoint()
    ctl.request_stop()
    with pytest.raises(StopRequested):
        ctl.checkpoint()
    ctl.checkpoint(soft=False)                           # посреди операции мягкая остановка не срабатывает
    ctl.reset()
    ctl.request_skip()
    assert ctl.take_skip() and not ctl.take_skip()


def test_partial_scan_rows_are_not_eligible_for_queue(store):
    aid = "account_01"
    scan_no = store.begin_scan(aid)
    rec = mk(store, aid, 991, "Partial row", scan_no=scan_no)
    store.set_decisions(aid, [rec.key], "delete")
    # No completed main/archive scans and no finish_scan call.
    assert plan.select_targets(store, aid) == []
    assert not plan.scan_is_complete(store, aid)


def test_scan_complete_requires_both_lists(store):
    aid = "account_01"
    n = store.begin_scan(aid)
    store.end_list_scan(aid, "main", 3, True, True)
    assert not plan.scan_is_complete(store, aid)
    store.end_list_scan(aid, "archive", 0, True, False)
    store.finish_scan(aid, n)
    assert plan.scan_is_complete(store, aid)


def test_build_run_can_restrict_error_retry_targets(store):
    aid = "account_01"
    a = mk(store, aid, 100, "Retry A")
    b = mk(store, aid, 101, "Retry B")
    store.set_decisions(aid, [a.key, b.key], "delete")
    full = plan.build_run(store, [aid])
    store.set_queue(full)
    store.update_item(aid, a.key, status=IS.ERROR, error="test error")
    restricted = plan.build_run(store, [aid], restrict_keys={aid: {a.key}})
    assert [it["key"] for it in restricted["accounts"][aid]["items"]] == [a.key]


def test_review_required_queue_is_not_offered_for_auto_recovery(store):
    aid = "account_01"
    a = mk(store, aid, 102, "Review row")
    store.set_decisions(aid, [a.key], "delete")
    q = plan.build_run(store, [aid])
    q["state"] = "review_required"
    store.set_queue(q)
    assert plan.needs_recovery(store) is None


def test_unpaired_surrogate_is_sanitized_in_chat_storage(tmp_path):
    """Telegram Web may return a lone UTF-16 surrogate in a chat title/preview."""
    from tgcleaner.util import clean_unicode

    bad = "Title \ud804 end 😀"
    assert clean_unicode(bad) == "Title � end 😀"
    assert clean_unicode("Emoji pair: \ud83d\ude00") == "Emoji pair: 😀"

    s = Store(tmp_path / "unicode-home")
    acc = s.add_account("Unicode account")
    rec = ChatRecord(key="p12345", peer_id=12345, list="main", title=bad, preview=bad)
    s.upsert_chat(acc.id, rec)
    s.flush_chats(force=True)

    raw = (tmp_path / "unicode-home" / "data" / "chats.json").read_bytes()
    raw.decode("utf-8")  # файл строго валиден как UTF-8
    restored = Store(tmp_path / "unicode-home").get_chat(acc.id, "p12345")
    assert restored is not None
    assert restored.title == "Title � end 😀"
    assert restored.preview == "Title � end 😀"


def test_unpaired_surrogate_is_safe_in_history_and_logs(tmp_path):
    from tgcleaner.events import EventBus

    s = Store(tmp_path / "history-home")
    s.log_history({"title": "Bad \ud804 title"})
    history = s.read_history()
    assert history[0]["title"] == "Bad � title"

    bus = EventBus(tmp_path / "logs")
    bus.log("Bad \ud804 title")
    content = (tmp_path / "logs" / "app.log").read_bytes().decode("utf-8")
    assert "Bad � title" in content
