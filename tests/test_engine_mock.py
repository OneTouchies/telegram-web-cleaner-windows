"""Движок против макета Web K (tests/mock_webk/index.html), собранного по исходникам tweb.

Макет повторяет структуру DOM, на которую опирается движок: строки .chatlist-chat[data-peer-id], <archive-dialog>,
вкладка #chats-archived-container, контекстное меню .btn-menu.contextmenu, окно .popup-delete-chat с флажком.
Это не настоящий Telegram: реальный Web K проверяется отдельным пробным прогоном (см. README).
"""
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

from tgcleaner import plan
from tgcleaner.engine import Ctx, clean_account, scan_account, verify_cleanup
from tgcleaner.events import EventBus, RunControl, StopRequested
from tgcleaner.models import CT, IS, LK
from tgcleaner.settings import Settings
from tgcleaner.store import Store
from tgcleaner.webk import WebK

MOCK = (Path(__file__).parent / "mock_webk" / "index.html").as_uri()


def fast() -> Settings:
    s = Settings()
    s.startup_wait_sec = 0
    s.poll_interval_sec = 0.2
    s.skip_interval_sec = 0.05
    s.action_delay_sec = 0
    s.scan_dwell_ms = 0
    s.scan_scroll_pause_sec = 0.1
    s.disappear_timeout_sec = 2
    s.disappear_recheck_sec = 0
    s.popup_timeout_sec = 3
    s.menu_timeout_sec = 2
    s.max_consecutive_errors = 50
    return s


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as p:
        if Path(p.chromium.executable_path).exists():
            b = p.chromium.launch(headless=True)
        else:  # как и само приложение: если Chromium Playwright нет, используем установленный Google Chrome
            try:
                b = p.chromium.launch(channel="chrome", headless=True)
            except Exception:
                pytest.skip("Нет ни Playwright Chromium, ни Google Chrome; выполните python -m playwright install chromium")
        yield b
        b.close()


class Env:
    pass


@pytest.fixture
def env(tmp_path, browser):
    made = []

    def make(n=20, archive=6, extra=None, query="", settings=None):
        e = Env()
        e.bus = EventBus(tmp_path / "logs")
        e.bus.keep_history = True
        e.store = Store(tmp_path, e.bus)
        e.s = settings or fast()
        e.store.settings = e.s
        e.acc = e.store.add_account("Тест")
        e.aid = e.acc.id
        e.page = browser.new_page(viewport={"width": 1000, "height": 700})
        made.append(e.page)
        e.page.goto(MOCK + query)
        e.page.evaluate("(o) => window.__mock.reset(o)", {"n": n, "archive": archive, "extra": extra or []})
        e.ctl = RunControl()
        e.wk = WebK(e.page, e.s, e.ctl)
        e.ctx = Ctx(store=e.store, bus=e.bus, ctl=e.ctl, s=e.s, aid=e.aid, wk=e.wk, me=e.wk.state().get("me"), run_id="t1")
        e.mock = lambda js, arg=None: e.page.evaluate(js, arg)
        e.has = lambda pid: e.page.evaluate("(i) => window.__mock.has(i)", pid)
        e.log = lambda: e.page.evaluate("() => window.__mock.log()")
        return e

    yield make
    for p in made:
        p.close()


def decide(e, keep=lambda c: False, delete=lambda c: c.type in (CT.PERSONAL, CT.BOT, CT.GROUP, CT.CHANNEL) and not c.protected):
    chats = e.store.chats(e.aid)
    e.store.set_decisions(e.aid, [c.key for c in chats if keep(c)], "keep")
    e.store.set_decisions(e.aid, [c.key for c in chats if not keep(c) and delete(c)], "delete")


def run_queue(e, **kw):
    q = plan.build_run(e.store, [e.aid], **kw)
    e.store.set_queue(q)
    clean_account(e.ctx)
    return q


def status(e, pid):
    it = e.store.queue_item(e.aid, f"p{pid}")
    return it["status"] if it else None


# ------------------------------------------------------------------------------------------------ сканирование
def test_scan_main_and_archive_with_lazy_loading(env):
    e = env(n=60, archive=30)
    res = scan_account(e.ctx)
    chats = e.store.chats(e.aid)
    st = e.mock("() => window.__mock.state()")
    assert res["complete"] and res["archive_present"]
    assert len(chats) == st["total"] == 62 + 30
    assert sum(c.list == LK.MAIN for c in chats) == 62 and sum(c.list == LK.ARCHIVE for c in chats) == 30
    assert len({c.peer_id for c in chats}) == len(chats)          # ни одного дубля
    assert not any(c.peer_id == 999999 for c in chats)            # строка из поиска чатом не считается
    assert all(c.identity == "peer" for c in chats)
    by = {c.peer_id: c for c in chats}
    assert by[1000].type == CT.SAVED and by[1000].protected
    assert by[777000].type == CT.SERVICE and by[777000].protected
    kinds = {c.type for c in chats}
    assert {CT.PERSONAL, CT.BOT, CT.GROUP, CT.CHANNEL} <= kinds
    assert all(c.type == CT.CHANNEL for c in chats if c.title.startswith("Channel") or c.title.startswith("Arch Channel"))
    assert all(c.type == CT.BOT for c in chats if "_bot" in c.title)
    assert e.mock("() => window.__mock.log()") == []              # сканирование ничего не нажимало
    assert not e.mock("() => window.__mock.menuOpen()")
    assert e.wk.snapshot()["mode"] == "main"                      # архив закрыт после сканирования


def test_scan_without_internals_probes_menu(env):
    e = env(n=20, archive=4, query="?internals=0")
    scan_account(e.ctx)
    by = {c.title: c for c in e.store.chats(e.aid)}
    assert by["Group 2"].type == CT.GROUP and by["Group 2"].type_source == "menu"
    assert by["Channel 3"].type == CT.CHANNEL
    assert by["Bot1_bot"].type == CT.PERSONAL                     # без внутреннего кэша бота от человека не отличить
    assert by["Saved Messages"].type == CT.SAVED                  # страховка по названию
    assert e.mock("() => window.__mock.log()") == [] and not e.mock("() => window.__mock.menuOpen()")


def test_scan_closes_search_overlay(env):
    e = env(n=10, archive=0)
    e.mock("() => window.__mock.openSearch()")
    scan_account(e.ctx)
    chats = e.store.chats(e.aid)
    assert len(chats) == 12 and not any(c.peer_id == 999999 for c in chats)
    assert e.store.scan_meta(e.aid)["lists"][LK.ARCHIVE]["count"] == 0   # архив пуст


# ------------------------------------------------------------------------------------------------ очистка
def test_cleanup_keeps_marked_and_handles_all_types(env):
    e = env(n=20, archive=6)
    scan_account(e.ctx)
    chats = e.store.chats(e.aid)
    keep_ids = {c.peer_id for c in chats if c.type == CT.PERSONAL and not c.protected}
    keep_ids = set(sorted(keep_ids)[:2]) | {c.peer_id for c in chats if c.list == LK.ARCHIVE and c.type == CT.GROUP}
    decide(e, keep=lambda c: c.peer_id in keep_ids)
    q = run_queue(e)
    items = e.store.queue_items(e.aid)
    assert not any(it["peer_id"] in keep_ids for it in items)     # сохранённые не попали в очередь
    assert all(it["status"] == IS.DONE for it in items), [(it["title"], it["status"], it["error"]) for it in items if it["status"] != IS.DONE]
    for it in items:
        assert not e.has(it["peer_id"])
    for pid in keep_ids | {1000, 777000}:
        assert e.has(pid)
    log = {x["id"]: x for x in e.log()}
    for it in items:
        x = log[it["peer_id"]]
        assert x["result"] == "confirm"
        if it["type"] in (CT.PERSONAL, CT.BOT):
            assert x["action"] == "delete_chat" and x["boxes"] == [True]      # «Also delete for» включён
        elif it["type"] == CT.GROUP:
            assert x["action"] == "leave_group" and x["boxes"] == []
        else:
            assert x["action"] == "leave_channel" and x["boxes"] == []
    assert any(it["list"] == LK.ARCHIVE for it in items)          # архив тоже очищен
    st = plan.account_stats(e.store, e.aid)
    assert st["remaining"] == 0 and st["errors"] == 0 and st["deleted_bots"] > 0 and st["left_groups"] > 0 and st["left_channels"] > 0
    assert e.wk.snapshot()["mode"] == "main"
    hist = e.store.read_history(e.aid)
    assert len([h for h in hist if h["result"] == "done"]) == len(items)
    assert verify_cleanup(e.ctx) == 0                             # повторное сканирование: удалённых в списках нет


def test_duplicate_titles_use_peer_id(env):
    extra = [{"id": 8001, "title": "HOTSKINS", "preview": "a", "type": "user"},
             {"id": 8002, "title": "HOTSKINS", "preview": "b", "type": "user"},
             {"id": -8003, "title": "HOTSKINS", "preview": "c", "type": "channel"}]
    e = env(n=10, archive=0, extra=extra)
    scan_account(e.ctx)
    decide(e, keep=lambda c: c.peer_id == 8001, delete=lambda c: c.peer_id in (8002, -8003))
    run_queue(e)
    assert e.has(8001) and not e.has(8002) and not e.has(-8003)


def test_no_also_delete_option_aborts_without_touching_chat(env):
    e = env(n=10, archive=0)
    scan_account(e.ctx)
    victim = next(c for c in e.store.chats(e.aid) if c.type == CT.PERSONAL and not c.protected)
    e.mock("(i) => window.__mock.cfg.noAlso.push(i)", victim.peer_id)
    decide(e, delete=lambda c: c.peer_id == victim.peer_id or c.type == CT.GROUP)
    run_queue(e)
    assert status(e, victim.peer_id) == IS.ERROR and e.has(victim.peer_id)
    assert "Also delete for" in e.store.queue_item(e.aid, victim.key)["error"]
    assert all(it["status"] == IS.DONE for it in e.store.queue_items(e.aid) if it["key"] != victim.key)
    assert [x for x in e.log() if x["id"] == victim.peer_id and x["result"] == "confirm"] == []


def test_popup_for_wrong_chat_is_cancelled(env):
    e = env(n=10, archive=0)
    scan_account(e.ctx)
    victim = next(c for c in e.store.chats(e.aid) if c.type == CT.GROUP)
    e.mock("(i) => window.__mock.cfg.titleMismatch.push(i)", victim.peer_id)
    decide(e, delete=lambda c: c.peer_id == victim.peer_id)
    run_queue(e)
    assert status(e, victim.peer_id) == IS.ERROR and e.has(victim.peer_id)
    assert e.log()[-1]["result"] == "cancel" and not e.mock("() => window.__mock.popupOpen()")


def test_row_that_does_not_disappear_is_retried_then_reported(env):
    e = env(n=10, archive=0)
    scan_account(e.ctx)
    chats = [c for c in e.store.chats(e.aid) if c.type == CT.PERSONAL and not c.protected]
    once, never = chats[0], chats[1]
    e.mock("(i) => window.__mock.cfg.failRemovalOnce.push(i)", once.peer_id)
    e.mock("(i) => window.__mock.cfg.failRemoval.push(i)", never.peer_id)
    decide(e, delete=lambda c: c.peer_id in (once.peer_id, never.peer_id))
    run_queue(e)
    assert status(e, once.peer_id) == IS.DONE and e.store.queue_item(e.aid, once.key)["attempts"] == 2
    assert status(e, never.peer_id) == IS.ERROR and e.has(never.peer_id)
    assert "не" in e.store.queue_item(e.aid, never.key)["error"]


def test_owner_group_remains_protected_even_if_legacy_setting_is_enabled(env):
    extra = [{"id": -9001, "title": "My Own Group", "preview": "x", "type": "group", "owner": True}]
    e = env(n=6, archive=0, extra=extra)
    scan_account(e.ctx)
    owner = e.store.get_chat(e.aid, "p-9001")
    assert owner.owner and owner.type == CT.GROUP
    e.s.allow_owner_leave = True  # legacy setting must not enable Delete Group
    decide(e, delete=lambda c: c.peer_id == -9001)
    run_queue(e)
    assert e.store.queue_items(e.aid) == [] and e.has(-9001)


def test_dry_run_changes_nothing(env):
    e = env(n=10, archive=3)
    scan_account(e.ctx)
    decide(e)
    before = e.mock("() => window.__mock.state()")
    e.ctx.dry_run = True
    run_queue(e, dry_run=True)
    assert e.mock("() => window.__mock.state()") == before
    items = e.store.queue_items(e.aid)
    assert items and all(it["status"] == IS.DRY_OK for it in items)
    assert all(x["result"] == "cancel" for x in e.log())


def test_skip_and_stop_and_resume_without_repeating(env):
    e = env(n=12, archive=0)
    scan_account(e.ctx)
    decide(e)
    q = plan.build_run(e.store, [e.aid])
    e.store.set_queue(q)
    first = q["accounts"][e.aid]["items"][0]["peer_id"]
    e.ctl.request_skip()                                           # ПРОПУСТИТЬ: первый кандидат остаётся нетронутым
    stops = []

    def stopper(ev):
        if ev.kind == "item_update" and ev.data.get("status") == IS.DONE and not stops:
            stops.append(1)
            e.ctl.request_stop()
    e.bus.subscribe(stopper)
    with pytest.raises(StopRequested):
        clean_account(e.ctx)
    items = e.store.queue_items(e.aid)
    done = [it for it in items if it["status"] == IS.DONE]
    assert status(e, first) == IS.SKIPPED and e.has(first) and len(done) == 1
    rec = plan.needs_recovery(e.store)
    assert rec and rec["remaining"] == len([it for it in items if it["status"] == IS.PENDING])
    deleted_before = [x["id"] for x in e.log() if x["result"] == "confirm"]
    plan.prepare_resume(e.store)                                   # перезапуск программы: очередь продолжается
    e.ctl.reset()
    e.bus._subs.clear()
    clean_account(e.ctx)
    confirms = [x["id"] for x in e.log() if x["result"] == "confirm"]
    assert len(confirms) == len(set(confirms))                     # ни одно подтверждённое удаление не повторено
    assert set(deleted_before) <= set(confirms)
    left = [it for it in e.store.queue_items(e.aid) if it["status"] not in (IS.DONE, IS.SKIPPED)]
    assert left == []


def test_interrupted_item_is_verified_not_blindly_repeated(env):
    e = env(n=10, archive=0)
    scan_account(e.ctx)
    chats = [c for c in e.store.chats(e.aid) if c.type == CT.PERSONAL and not c.protected]
    gone, still = chats[0], chats[1]
    decide(e, delete=lambda c: c.peer_id in (gone.peer_id, still.peer_id))
    q = plan.build_run(e.store, [e.aid])
    e.store.set_queue(q)
    e.mock("(i) => window.__mock.remove(i)", gone.peer_id)         # удаление прошло, но программа упала до записи результата
    e.store.update_item(e.aid, gone.key, status=IS.PROCESSING)
    e.store.update_item(e.aid, still.key, status=IS.PROCESSING)
    plan.prepare_resume(e.store)
    assert e.store.queue_item(e.aid, gone.key)["verify"] is True
    scan_account(e.ctx)
    clean_account(e.ctx)
    assert status(e, gone.peer_id) == IS.DONE and "подтверждено проверкой" in e.store.queue_item(e.aid, gone.key)["detail"]
    assert status(e, still.peer_id) == IS.DONE and not e.has(still.peer_id)
    assert len([x for x in e.log() if x["id"] == gone.peer_id]) == 0   # уже исчезнувший чат повторно не трогали


def test_live_frame_follows_row_and_vanishes(env):
    e = env(n=10, archive=0)
    scan_account(e.ctx)
    pid = next(c.peer_id for c in e.store.chats(e.aid) if c.type == CT.PERSONAL and not c.protected)
    frame = "() => getComputedStyle(document.getElementById('__tc_frame')).display"
    e.wk.live(peer=pid, panel={"account": "Аккаунт 1", "op": "тест", "chat": "x", "stage": "s", "done": 1, "left": 2})
    e.wk.idle(0.3)
    assert e.mock(frame) == "block"
    box = e.mock("(i) => { const r = document.querySelector('[data-peer-id=\"' + i + '\"]').getBoundingClientRect(); const f = document.getElementById('__tc_frame').getBoundingClientRect(); return [r.top, f.top, r.height, f.height]; }", pid)
    assert abs(box[0] - box[1]) < 3 and abs(box[2] - box[3]) < 4   # рамка точно на строке
    e.mock("(i) => window.__mock.remove(i)", pid)                  # строка удалена — рамка гаснет сама
    e.wk.idle(0.3)
    assert e.mock(frame) == "none"
    other = next(c.peer_id for c in e.store.chats(e.aid) if c.type == CT.BOT)
    e.wk.live(peer=other)
    e.wk.idle(0.2)
    e.wk.live(peer=None)                                           # конец операции: рамка исчезает сразу
    e.wk.idle(0.2)
    assert e.mock(frame) == "none"
