"""Интерфейс без показа на экране (QT_QPA_PLATFORM=offscreen): группировка, отметки, фильтры, события, предпросмотр."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import pytest

pytest.importorskip("PySide6")
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from tgcleaner import plan
from tgcleaner.events import EventBus
from tgcleaner.gui.dialogs import CleanupDialog, SettingsDialog
from tgcleaner.gui.main_window import MainWindow
from tgcleaner.models import CT, IS, LK, ChatRecord
from tgcleaner.orchestrator import Orchestrator
from tgcleaner.store import Store

CS = Qt.CheckState


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def win(qapp, tmp_path):
    bus = EventBus(tmp_path / "logs")
    store = Store(tmp_path, bus)
    a1, a2 = store.add_account("Основной"), store.add_account("Рабочий")
    data = [(1000, CT.SAVED, LK.MAIN, "Saved Messages", True), (2001, CT.PERSONAL, LK.MAIN, "Alice", False),
            (3001, CT.BOT, LK.MAIN, "FanPay Bonus", False), (-4001, CT.GROUP, LK.MAIN, "Project chat", False),
            (-5001, CT.CHANNEL, LK.ARCHIVE, "News channel", False), (2002, CT.PERSONAL, LK.ARCHIVE, "Old friend", False)]
    for aid in (a1.id, a2.id):
        n = store.begin_scan(aid)
        for pid, t, lst, title, prot in data:
            store.upsert_chat(aid, ChatRecord(key=f"p{pid}", peer_id=pid, list=lst, type=t, title=title, preview="msg " + title,
                                              protected=prot, scan_no=n))
        store.end_list_scan(aid, LK.MAIN, sum(1 for row in data if row[2] == LK.MAIN), True, True)
        store.end_list_scan(aid, LK.ARCHIVE, sum(1 for row in data if row[2] == LK.ARCHIVE), True, True)
        store.finish_scan(aid, n)
    w = MainWindow(store, bus, Orchestrator(store, bus), tmp_path)
    w.show()
    qapp.processEvents()
    yield w
    w.timer.stop()
    w.close()


def item(w, aid, pid):
    return w.rows[(aid, f"p{pid}")]


def test_tree_is_grouped_by_account_and_undecided_is_review(win):
    assert list(win.heads) == [a.id for a in win.store.accounts]
    a1 = win.store.accounts[0].id
    assert win.heads[a1].childCount() == 6
    assert item(win, a1, 2001).checkState(0) == CS.PartiallyChecked          # новый диалог: «Требует проверки»
    assert "Требует проверки" in item(win, a1, 2001).text(6)
    assert item(win, a1, 1000).checkState(0) == CS.Checked and not (item(win, a1, 1000).flags() & Qt.ItemFlag.ItemIsUserCheckable)


def test_checkbox_writes_decision_and_survives_restart(win, tmp_path):
    a1 = win.store.accounts[0].id
    item(win, a1, 2001).setCheckState(0, CS.Checked)
    item(win, a1, 3001).setCheckState(0, CS.Unchecked)
    assert win.store.decision(a1, "p2001") == "keep" and win.store.decision(a1, "p3001") == "delete"
    assert item(win, a1, 3001).text(6) == "В очереди" and item(win, a1, 2001).text(6) == "Сохранён"
    st2 = Store(tmp_path, EventBus())                                         # «перезапуск»: отметки на месте
    assert st2.decision(a1, "p2001") == "keep" and st2.decision(a1, "p3001") == "delete"
    st = plan.preview(win.store, [a1])["accounts"][a1]
    assert st["to_delete"] == 1 and st["kept"] == 2                           # «Избранное» и Alice сохранены


def test_filters_and_bulk_actions(win):
    a1, a2 = (a.id for a in win.store.accounts)
    win.f_type.setCurrentIndex(2)                                            # только боты
    assert not item(win, a1, 3001).isHidden() and item(win, a1, 2001).isHidden()
    win.tree.setCurrentItem(win.heads[a1])
    win.bulk("keep")                                                         # только видимые строки выбранного аккаунта
    assert win.store.decision(a1, "p3001") == "keep" and win.store.decision(a1, "p2001") is None
    assert win.store.decision(a2, "p3001") is None
    win.f_type.setCurrentIndex(0)
    win.f_text.setText("old friend")
    assert [k for k, it in win.rows.items() if not it.isHidden()] == [(a1, "p2002"), (a2, "p2002")]   # поиск по всем профилям
    win.f_text.setText("")
    win.bulk_category(lambda c: c.list == LK.ARCHIVE, "delete")
    assert win.store.decision(a1, "p-5001") == "delete" and win.store.decision(a1, "p2002") == "delete"
    win.bulk("invert")
    assert win.store.decision(a1, "p-5001") == "keep" and win.store.decision(a1, "p3001") == "delete"
    assert win.store.decision(a1, "p1000") is None                           # защищённые не затрагиваются


def test_events_update_the_view(win):
    a1 = win.store.accounts[0].id
    n = win.store.scan_meta(a1).get("scan_no", 1)
    rec = ChatRecord(key="p7777", peer_id=7777, list=LK.MAIN, type=CT.PERSONAL, title="Новый чат", preview="привет", scan_no=n)
    win.store.upsert_chat(a1, rec)
    win.bus.emit("chat_found", a1, chat=rec.to_dict(), new=True)             # диалог появляется в таблице сразу
    win.bus.log("Аккаунт 1 — загружен.", a1)
    win.bus.emit("stage", a1, key="p7777", idx=3, name="Тип действия определён", title="Новый чат")
    win.pump()
    assert (a1, "p7777") in win.rows and win.rows[(a1, "p7777")].text(4) == "Новый чат"
    assert "загружен" in win.log.toPlainText() and win.stage_list.currentRow() == 3
    assert win.l_chat.text() == "Новый чат"


def test_cleanup_dialog_and_settings(win):
    a1, a2 = (a.id for a in win.store.accounts)
    win.store.set_decisions(a1, ["p2001"], "delete")
    dlg = CleanupDialog(win.store, win, aids=[a1])
    assert dlg.total == 1 and dlg.ok.isEnabled()
    assert dlg.options()["skip_preflight"] is False
    dlg.cb_fast.setChecked(True)
    assert dlg.options()["skip_preflight"] is True
    assert "БЫСТРЫЙ РЕЖИМ" in dlg.readiness.text()
    dlg.cb_fast.setChecked(False)
    dlg.cb_und.setChecked(True)                                              # с «Требует проверки» очередь больше
    assert dlg.total > 1
    dlg.cb_und.setChecked(False)
    dlg.lst.item(0).setCheckState(CS.Unchecked)
    assert dlg.total == 0 and not dlg.ok.isEnabled()
    sd = SettingsDialog(win.store.settings, win)
    sd.w["poll_interval_sec"].setValue(5)
    sd.apply()
    assert win.store.settings.poll_interval_sec == 5


def test_screenshot(win, tmp_path):
    win.tree.collapseAll()
    win.bus.log("Аккаунт 1 — загружен.", None)
    win.bus.emit("stage", win.store.accounts[0].id, key="p3001", idx=4, name="Окно подтверждения найдено", title="FanPay Bonus")
    win.pump()
    win.tree.expandAll()
    win.resize(1480, 900)
    QApplication.processEvents()
    out = os.environ.get("TGC_SCREENSHOT") or str(tmp_path / "gui.png")
    assert win.grab().save(out)
