"""Оркестратор целиком: запуск Chrome-профиля через Playwright, проверка входа, 2 аккаунта подряд, СТОП и продолжение."""
import time
from pathlib import Path

from tgcleaner import plan
from tgcleaner.events import EventBus
from tgcleaner.models import CT, IS
from tgcleaner.orchestrator import Orchestrator
from tgcleaner.settings import Settings
from tgcleaner.store import Store

MOCK = (Path(__file__).parent / "mock_webk" / "index.html").as_uri()


def make(tmp_path, query="?n=8&a=3", accounts=2, **over):
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        if not Path(p.chromium.executable_path).exists():
            import pytest
            pytest.skip("Playwright Chromium не установлен; выполните python -m playwright install chromium")
    bus = EventBus(tmp_path / "logs")
    bus.keep_history = True
    store = Store(tmp_path, bus)
    s = Settings()
    for k, v in dict(startup_wait_sec=0, poll_interval_sec=0.2, skip_interval_sec=0.05, action_delay_sec=0, scan_dwell_ms=0,
                     scan_scroll_pause_sec=0.1, disappear_timeout_sec=2, disappear_recheck_sec=0, popup_timeout_sec=3,
                     menu_timeout_sec=2, ready_timeout_sec=20, chrome_path="bundled", headless=True, viewport_w=1000,
                     viewport_h=700, start_url=MOCK + query, on_profile_error="stop").items():
        setattr(s, k, v)
    for k, v in over.items():
        setattr(s, k, v)
    store.settings = s
    accs = [store.add_account(f"Аккаунт-{i + 1}") for i in range(accounts)]
    return bus, store, Orchestrator(store, bus), accs


def wait(orch, timeout=300):
    end = time.time() + timeout
    while orch.busy and time.time() < end:
        time.sleep(0.3)
    assert not orch.busy, "работа не завершилась вовремя"


def decide_all(store, aid, keep_n=2):
    chats = store.chats(aid)
    pers = sorted((c for c in chats if c.type == CT.PERSONAL and not c.protected), key=lambda c: c.peer_id)
    keep = {c.key for c in pers[:keep_n]}
    store.set_decisions(aid, keep, "keep")
    store.set_decisions(aid, [c.key for c in chats if c.key not in keep and not c.protected and c.type != CT.UNKNOWN], "delete")
    return keep


def kinds(bus, kind):
    return [e for e in bus.history if e.kind == kind]


def test_scan_cleanup_two_accounts_in_order(tmp_path):
    bus, store, orch, (a1, a2) = make(tmp_path)
    orch.start_scan([a1.id, a2.id])
    wait(orch)
    assert [e.data["ok"] for e in kinds(bus, "job_finished")] == [True]
    for a in (a1, a2):
        assert len(store.chats(a.id)) == 10 + 3 and store.get_account(a.id).tg_user_id == 1000   # личность аккаунта определена
        assert any(e.kind == "chat_found" and e.account_id == a.id for e in bus.history)          # диалоги сразу пошли в таблицу
    keeps = {a.id: decide_all(store, a.id) for a in (a1, a2)}
    orch.start_cleanup([a1.id, a2.id])
    wait(orch)
    q = store.queue
    assert q["state"] == "finished" and [q["accounts"][a.id]["status"] for a in (a1, a2)] == ["done", "done"]
    for a in (a1, a2):
        items = store.queue_items(a.id)
        assert items and all(it["status"] == IS.DONE for it in items), [(i["title"], i["status"], i["error"]) for i in items]
        assert not any(it["key"] in keeps[a.id] for it in items)
        assert plan.account_stats(store, a.id)["remaining"] == 0
    order = [e.account_id for e in bus.history if e.kind == "account_state" and e.data["state"] == "running"]
    assert order[-2:] == [a1.id, a2.id]                                  # первый аккаунт полностью раньше второго
    assert kinds(bus, "run_finished")


def test_stop_then_resume_does_not_repeat_confirmed_deletions(tmp_path):
    bus, store, orch, (a1,) = make(tmp_path, accounts=1)
    orch.start_scan([a1.id])
    wait(orch)
    decide_all(store, a1.id)
    hit = []

    def stopper(ev):
        if ev.kind == "item_update" and ev.data.get("status") == IS.DONE and not hit:
            hit.append(ev.data["key"])
            orch.stop()
    bus.subscribe(stopper)
    orch.start_cleanup([a1.id])
    wait(orch)
    assert store.queue["state"] == "stopped" and plan.needs_recovery(store)
    first = hit[0]
    assert store.queue_item(a1.id, first)["status"] == IS.DONE
    bus._subs.clear()
    orch.resume_queue()
    wait(orch)
    assert store.queue["state"] == "finished"
    done_hist = [h for h in store.read_history(a1.id) if h["result"] == "done" and h["key"] == first]
    assert len(done_hist) == 1 and store.queue_item(a1.id, first)["attempts"] == 1   # подтверждённое удаление не повторялось
    # макет без состояния возвращает удалённый в первом запуске чат после перезагрузки страницы, поэтому проверка после очистки
    # честно помечает именно его; остальные пункты завершены
    rest = [(it["title"], it["status"], it["error"]) for it in store.queue_items(a1.id) if it["key"] != first]
    assert all(st in (IS.DONE, IS.NOT_FOUND) for _, st, _ in rest), rest


def test_missing_login_is_reported_not_skipped_silently(tmp_path):
    bus, store, orch, (a1, a2) = make(tmp_path, query="?auth=1")
    orch.start_scan([a1.id, a2.id])
    wait(orch, 60)
    fin = kinds(bus, "job_finished")[-1]
    assert fin.data["ok"] is False and "вход" in fin.data["error"]
    texts = " ".join(e.data["text"] for e in bus.history if e.kind == "log" and e.data.get("level") == "error")
    assert "не выполнен вход" in texts                                  # причина остановки видна в журнале
    assert not any(e.kind == "account_state" and e.account_id == a2.id for e in bus.history)   # второй аккаунт не тронут


def test_skip_policy_moves_on_but_reports(tmp_path):
    bus, store, orch, (a1, a2) = make(tmp_path, query="?auth=1", on_profile_error="skip")
    orch.start_scan([a1.id, a2.id])
    wait(orch, 90)
    states = [(e.account_id, e.data["state"]) for e in bus.history if e.kind == "account_state" and e.data["state"] != "running"]
    assert states == [(a1.id, "skipped"), (a2.id, "skipped")]
    assert any("пропущен по решению" in e.data["text"] for e in bus.history if e.kind == "log")
