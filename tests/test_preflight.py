"""Preflight queue tests: all selected profiles must match the reviewed cleanup plan."""
from dataclasses import replace

import pytest

from tgcleaner import plan
from tgcleaner.events import EventBus
from tgcleaner.models import CT, LK, ChatRecord, IS, make_key
from tgcleaner.orchestrator import JobAbort, Orchestrator
from tgcleaner.store import Store


def make_store(tmp_path):
    store = Store(tmp_path / "home")
    acc = store.add_account("Preflight")
    aid = acc.id
    scan_no = store.begin_scan(aid)
    rec = ChatRecord(key=make_key(8001, LK.MAIN, "Target"), peer_id=8001, list=LK.MAIN,
                     type=CT.PERSONAL, title="Target", preview="last message",
                     scan_no=scan_no)
    store.upsert_chat(aid, rec)
    store.end_list_scan(aid, LK.MAIN, 1, True, True)
    store.end_list_scan(aid, LK.ARCHIVE, 0, True, False)
    store.finish_scan(aid, scan_no)
    store.set_decisions(aid, [rec.key], "delete")
    bus = EventBus(tmp_path / "logs")
    bus.keep_history = True
    return store, bus, aid, rec.key


def mock_full_scan(store, aid, *, title=None):
    scan_no = store.begin_scan(aid)
    records = store.chats(aid)
    for rec in records:
        new = replace(rec, scan_no=scan_no, title=(title if title is not None and rec.key == "p8001" else rec.title))
        store.upsert_chat(aid, new)
    main_count = sum(1 for c in records if c.list == LK.MAIN)
    archive_count = sum(1 for c in records if c.list == LK.ARCHIVE)
    store.end_list_scan(aid, LK.MAIN, main_count, True, True)
    store.end_list_scan(aid, LK.ARCHIVE, archive_count, True, False)
    store.finish_scan(aid, scan_no)


def test_preflight_passes_when_target_identity_is_unchanged(tmp_path):
    store, bus, aid, key = make_store(tmp_path)
    q = plan.build_run(store, [aid])
    store.set_queue(q)
    orch = Orchestrator(store, bus)
    orch._run_account = lambda account_id, mode, require_identity=False: (mock_full_scan(store, account_id), ("done", ""))[1]

    result = orch._preflight_cleanup_queue(q, [aid])
    assert result["state"] == "created"
    assert [it["key"] for it in result["accounts"][aid]["items"]] == [key]
    assert plan.scan_is_complete(store, aid)


def test_preflight_requires_new_review_when_target_title_changes(tmp_path):
    store, bus, aid, key = make_store(tmp_path)
    q = plan.build_run(store, [aid])
    store.set_queue(q)
    orch = Orchestrator(store, bus)
    orch._run_account = lambda account_id, mode, require_identity=False: (mock_full_scan(store, account_id, title="Renamed target"), ("done", ""))[1]

    with pytest.raises(JobAbort, match="очередь изменилась"):
        orch._preflight_cleanup_queue(q, [aid])
    assert store.queue["state"] == "review_required"
    assert plan.needs_recovery(store) is None


def test_only_errors_preflight_keeps_the_frozen_error_target_set(tmp_path):
    store, bus, aid, key = make_store(tmp_path)
    initial = plan.build_run(store, [aid])
    store.set_queue(initial)
    store.update_item(aid, key, status=IS.ERROR, error="previous error")
    retry = plan.build_run(store, [aid], only_errors=True)
    store.set_queue(retry)
    orch = Orchestrator(store, bus)
    orch._run_account = lambda account_id, mode, require_identity=False: (mock_full_scan(store, account_id), ("done", ""))[1]

    result = orch._preflight_cleanup_queue(retry, [aid])
    assert result["options"]["only_errors"] is True
    assert [it["key"] for it in result["accounts"][aid]["items"]] == [key]


def test_resume_preflight_does_not_requeue_completed_items(tmp_path):
    store, bus, aid, first_key = make_store(tmp_path)
    scan_no = store.scan_meta(aid)["complete_no"]
    second = ChatRecord(
        key=make_key(8002, LK.MAIN, "Second target"), peer_id=8002, list=LK.MAIN,
        type=CT.PERSONAL, title="Second target", preview="another last message",
        scan_no=scan_no
    )
    store.upsert_chat(aid, second)
    store.set_decisions(aid, [second.key], "delete")
    initial = plan.build_run(store, [aid])
    store.set_queue(initial)
    store.update_item(aid, first_key, status=IS.DONE, verify=True)
    store.queue["state"] = "resuming"
    store.save_queue()

    orch = Orchestrator(store, bus)
    orch._run_account = lambda account_id, mode, require_identity=False: (mock_full_scan(store, account_id), ("done", ""))[1]

    result = orch._preflight_cleanup_queue(store.queue, [aid])
    keys = [it["key"] for it in result["accounts"][aid]["items"]]
    assert keys == [second.key]
    assert first_key not in keys


def test_fast_cleanup_skips_global_and_per_account_preflight(tmp_path):
    import time

    store, bus, aid, key = make_store(tmp_path)
    orch = Orchestrator(store, bus)
    seen = {}

    def forbidden_preflight(*args, **kwargs):
        raise AssertionError("fast mode must not run the global preflight")

    def fake_run_account(account_id, mode, **kwargs):
        seen.update(kwargs)
        assert account_id == aid and mode == "cleanup"
        for item in list(store.queue_items(aid)):
            if item["status"] in (IS.PENDING, IS.PROCESSING):
                store.update_item(aid, item["key"], status=IS.DONE, error="")
        return "done", ""

    orch._preflight_cleanup_queue = forbidden_preflight
    orch._run_account = fake_run_account
    orch.start_cleanup([aid], skip_preflight=True)
    deadline = time.time() + 10
    while orch.busy and time.time() < deadline:
        time.sleep(0.02)

    assert not orch.busy
    assert store.queue["state"] == "finished"
    assert store.queue["options"]["skip_preflight"] is True
    assert store.queue_item(aid, key)["status"] == IS.DONE
    assert seen["skip_preflight"] is True
