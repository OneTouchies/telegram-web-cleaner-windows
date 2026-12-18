"""Главное окно Telegram Cleaner 1.0.0 (PySide6): таблица по аккаунтам, отметки, фильтры, LIVE, журнал, статистика, история."""
from __future__ import annotations

import html
import time
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QAction, QBrush, QColor, QDesktopServices, QFont
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QFileDialog, QHBoxLayout, QHeaderView,
                               QInputDialog, QLabel, QLineEdit, QListWidget, QMainWindow, QMenu, QMessageBox,
                               QPlainTextEdit, QProgressBar, QPushButton, QSplitter, QSystemTrayIcon, QTableWidget,
                               QTableWidgetItem, QTabWidget, QToolBar, QTreeWidget, QTreeWidgetItem, QVBoxLayout,
                               QWidget)

from .. import APP_NAME, VERSION, legacy, plan, reports
from ..classify import ACTION_LABEL
from ..events import EventBus
from ..models import CT, LIST_LABEL, LK, STAGES, TYPE_LABEL
from ..orchestrator import Orchestrator
from ..store import Store
from ..util import short
from .dialogs import CleanupDialog, SettingsDialog, ask_profile_error
from .theme import DARK, LIGHT, LOG_COLORS, STATE_COLORS

COLS = ["Сохранить", "Аккаунт", "Список", "Тип", "Название", "Превью", "Статус"]
SUBTYPE = {"supergroup": "супергруппа", "basic_group": "группа", "forum": "форум", "broadcast": "канал",
           "deleted": "удалённый аккаунт", "saved": "Избранное", "service": "служебный"}
CATEGORIES = [("Личные", lambda c: c.type == CT.PERSONAL), ("Боты", lambda c: c.type == CT.BOT),
              ("Группы", lambda c: c.type == CT.GROUP), ("Каналы", lambda c: c.type == CT.CHANNEL),
              ("Архив", lambda c: c.list == LK.ARCHIVE), ("Неизвестные", lambda c: c.type == CT.UNKNOWN)]
CS = Qt.CheckState
ROLE = Qt.ItemDataRole.UserRole


class MainWindow(QMainWindow):
    def __init__(self, store: Store, bus: EventBus, orch: Orchestrator, home: Path):
        super().__init__()
        self.store, self.bus, self.orch, self.home = store, bus, orch, Path(home)
        self.rows: dict[tuple, QTreeWidgetItem] = {}
        self.heads: dict[str, QTreeWidgetItem] = {}
        self._loading = False
        self._dirty: set[str] = set()
        self._stats_dirty, self._stats_t = True, 0.0
        self._sort_order = Qt.SortOrder.AscendingOrder
        self._live_aid = None
        self._notified = False
        self.setWindowTitle(f"{APP_NAME} {VERSION}")
        self.resize(1480, 900)
        self._build_ui()
        self.apply_theme()
        self.rebuild_tree()
        self.refresh_stats()
        self.set_running(False)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.pump)
        self.timer.start(120)

    # ============================================================ построение интерфейса
    def _act(self, text: str, fn, tip: str = "") -> QAction:
        a = QAction(text, self)
        a.triggered.connect(lambda _=False: fn())
        if tip:
            a.setToolTip(tip)
        return a

    def _build_ui(self) -> None:
        tb = QToolBar("Основное")
        tb.setMovable(False)
        self.addToolBar(tb)
        self.a_add = self._act("＋ Добавить профиль", self.act_add)
        self.a_open = self._act("🌐 Открыть профиль", self.act_open_profile, "Окно браузера для входа в аккаунт вручную")
        self.a_restore = self._act("🛠 Восстановить профиль", self.act_restore, "Закрыть зависший Chrome профиля, убрать блокировки")
        self.a_scan = self._act("🔍 Сканировать выбранный", self.act_scan_selected)
        self.a_scan_all = self._act("🔍 Сканировать все", self.act_scan_all)
        self.a_clean = self._act("🧹 Очистка…", lambda: self.act_cleanup(False))
        self.a_retry = self._act("↻ Повторить ошибки", lambda: self.act_cleanup(True))
        self.a_pause = self._act("⏸ ПАУЗА", self.orch.pause)
        self.a_resume = self._act("▶ ПРОДОЛЖИТЬ", self.act_resume)
        self.a_stop = self._act("⏹ СТОП", self.act_stop, "Остановка после завершения текущего безопасного шага")
        self.a_skip = self._act("⏭ ПРОПУСТИТЬ", self.orch.skip, "Отказаться от текущего диалога без удаления")
        self.a_restart = self._act("⟳ ПЕРЕЗАПУСК ПРОФИЛЯ", self.orch.restart_profile)
        for a in (self.a_add, self.a_open, self.a_restore, self.a_scan, self.a_scan_all):
            tb.addAction(a)
        tb.addSeparator()
        for a in (self.a_clean, self.a_retry):
            tb.addAction(a)
        tb.addSeparator()
        self.addToolBarBreak()
        tb2 = QToolBar("Управление ходом")
        tb2.setMovable(False)
        self.addToolBar(tb2)
        for a in (self.a_pause, self.a_resume, self.a_stop, self.a_skip, self.a_restart):
            tb2.addAction(a)
        self.start_actions = [self.a_add, self.a_open, self.a_restore, self.a_scan, self.a_scan_all, self.a_clean, self.a_retry]

        m = self.menuBar()
        f = m.addMenu("Файл")
        f.addAction(self._act("Экспорт отчёта (TXT / CSV / JSON)…", self.act_export))
        f.addAction(self._act("Резервная копия данных", self.act_backup))
        f.addAction(self._act("Импорт из v4.19…", self.act_import_v4))
        f.addAction(self._act("Открыть папку данных", lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.home)))))
        f.addAction(self._act("Открыть папку диагностики меню", self.act_open_diagnostics))
        f.addSeparator()
        f.addAction(self._act("Выход", self.close))
        s = m.addMenu("Настройки")
        s.addAction(self._act("Параметры…", self.act_settings))
        s.addAction(self._act("Тёмная / светлая тема", self.toggle_theme))
        h = m.addMenu("Справка")
        h.addAction(self._act("О программе", self.act_about))

        central = QWidget()
        self.setCentralWidget(central)
        lay = QVBoxLayout(central)
        lay.setContentsMargins(8, 6, 8, 4)

        fl = QHBoxLayout()
        self.f_text = QLineEdit()
        self.f_text.setPlaceholderText("Поиск по всем профилям: название, превью, @username (несколько слов — все должны совпасть)")
        self.f_type = QComboBox()
        for t, v in [("Все типы", None), ("Личные", CT.PERSONAL), ("Боты", CT.BOT), ("Группы", CT.GROUP),
                     ("Каналы", CT.CHANNEL), ("Неизвестные", CT.UNKNOWN), ("Защищённые", CT.SAVED)]:
            self.f_type.addItem(t, v)
        self.f_list = QComboBox()
        for t, v in [("Основные и архив", None), ("Только основные", LK.MAIN), ("Только архив", LK.ARCHIVE)]:
            self.f_list.addItem(t, v)
        self.f_state = QComboBox()
        for t, v in [("Любой статус", None), ("Сохранён", "kept"), ("Требует проверки", "review"), ("В очереди", "queued"),
                     ("Обработан", "done"), ("Ошибка", "error"), ("Пропущен", "skipped"), ("Не найден", "not_found")]:
            self.f_state.addItem(t, v)
        for w in (self.f_type, self.f_list, self.f_state):
            w.currentIndexChanged.connect(self.apply_filters)
        self.f_text.textChanged.connect(self.apply_filters)
        fl.addWidget(self.f_text, 3)
        for w in (self.f_type, self.f_list, self.f_state):
            fl.addWidget(w, 1)
        lay.addLayout(fl)

        bl = QHBoxLayout()
        self.cb_all = QCheckBox("для всех аккаунтов")
        self.cb_all.setToolTip("Выключено: массовые действия применяются к выбранному в таблице аккаунту")
        bl.addWidget(QLabel("Отметки (видимые строки):"))
        self.mark_widgets = []
        for text, fn, tip in [("☑ Оставить все", lambda: self.bulk("keep"), "Поставить галочку «оставить»"),
                              ("☐ Снять все (в очередь)", lambda: self.bulk("delete"), "Снять галочки: диалоги попадут в очередь очистки"),
                              ("⇄ Инвертировать", lambda: self.bulk("invert"), "Оставить ↔ в очередь"),
                              ("Сбросить решение", lambda: self.bulk(None), "Вернуть «Требует проверки»")]:
            b = QPushButton(text)
            b.setToolTip(tip)
            b.clicked.connect(fn)
            bl.addWidget(b)
            self.mark_widgets.append(b)
        cat = QPushButton("Категории ▾")
        menu = QMenu(cat)
        for title, value in (("Оставить", "keep"), ("В очередь", "delete"), ("Сбросить решение", None)):
            sub = menu.addMenu(title + " — категорию")
            for name, pred in CATEGORIES:
                action = self._act(name, lambda p=pred, v=value: self.bulk_category(p, v))
                sub.addAction(action)
                self.mark_widgets.append(action)
        cat.setMenu(menu)
        bl.addWidget(cat)
        self.mark_widgets.extend([cat, self.cb_all])
        bl.addWidget(self.cb_all)
        bl.addStretch(1)
        self.l_hint = QLabel("☑ оставить · ☐ в очередь · ◩ требует проверки (не удаляется без вашего решения)")
        self.l_hint.setObjectName("muted")
        bl.addWidget(self.l_hint)
        lay.addLayout(bl)

        split = QSplitter(Qt.Orientation.Vertical)
        self.tree = QTreeWidget()
        self.tree.setColumnCount(len(COLS))
        self.tree.setHeaderLabels(COLS)
        self.tree.setUniformRowHeights(True)
        self.tree.setSelectionMode(QTreeWidget.SelectionMode.ExtendedSelection)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self.on_context)
        self.tree.itemChanged.connect(self.on_item_changed)
        hd = self.tree.header()
        hd.setSectionsClickable(True)
        hd.sectionClicked.connect(self.sort_by)
        for i, w in enumerate([110, 100, 90, 160, 320, 400, 260]):
            self.tree.setColumnWidth(i, w)
        split.addWidget(self.tree)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_live_tab(), "LIVE")
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(8000)
        self.tabs.addTab(self.log, "Журнал")
        self.stats = QTableWidget(0, 1)
        self.stats.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.tabs.addTab(self.stats, "Статистика")
        self.tabs.addTab(self._build_history_tab(), "История операций")
        split.addWidget(self.tabs)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)
        lay.addWidget(split, 1)
        self.status = self.statusBar()
        self.status.showMessage("Готово. Добавьте профили, войдите в аккаунты и запустите сканирование.")
        self.tray = QSystemTrayIcon(self.windowIcon(), self) if QSystemTrayIcon.isSystemTrayAvailable() else None

    def _build_live_tab(self) -> QWidget:
        w = QWidget()
        lay = QHBoxLayout(w)
        self.stage_list = QListWidget()
        self.stage_list.setMaximumWidth(290)
        for i, s in enumerate(STAGES, 1):
            self.stage_list.addItem(f"{i}. {s}")
        lay.addWidget(self.stage_list)
        right = QVBoxLayout()
        self.l_acc, self.l_op, self.l_chat, self.l_counts = QLabel("—"), QLabel("—"), QLabel("—"), QLabel("—")
        self.l_chat.setObjectName("big")
        self.l_chat.setWordWrap(True)
        for cap, lab in (("Аккаунт", self.l_acc), ("Операция", self.l_op), ("Диалог", self.l_chat), ("Счётчики", self.l_counts)):
            row = QHBoxLayout()
            c = QLabel(cap + ":")
            c.setObjectName("muted")
            c.setMinimumWidth(90)
            row.addWidget(c)
            row.addWidget(lab, 1)
            right.addLayout(row)
        self.progress = QProgressBar()
        right.addWidget(self.progress)
        self.feed = QPlainTextEdit()
        self.feed.setReadOnly(True)
        self.feed.setMaximumBlockCount(300)
        right.addWidget(self.feed, 1)
        lay.addLayout(right, 1)
        return w

    def _build_history_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        top = QHBoxLayout()
        b = QPushButton("Обновить")
        b.clicked.connect(self.refresh_history)
        top.addWidget(b)
        top.addWidget(QLabel("Последние 500 операций. Полная история — data/history.jsonl."))
        top.addStretch(1)
        lay.addLayout(top)
        self.hist = QTableWidget(0, 9)
        self.hist.setHorizontalHeaderLabels(["Время", "Аккаунт", "Название", "Тип", "Список", "Действие", "Результат", "Этап", "Причина"])
        self.hist.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.hist.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        for i, wd in enumerate([150, 80, 240, 90, 80, 220, 90, 190, 380]):
            self.hist.setColumnWidth(i, wd)
        lay.addWidget(self.hist)
        return w

    def apply_theme(self) -> None:
        QApplication.instance().setStyleSheet(DARK if self.store.settings.theme == "dark" else LIGHT)

    def toggle_theme(self) -> None:
        self.store.settings.theme = "light" if self.store.settings.theme == "dark" else "dark"
        self.store.save_settings()
        self.apply_theme()

    # ============================================================ дерево: аккаунты и диалоги
    def head_text(self, aid: str) -> str:
        chats = self.store.chats(aid)
        keep = sum(1 for c in chats if self.store.decision(aid, c.key) == "keep" or c.protected)
        queued = sum(1 for c in chats if not c.protected and self.store.decision(aid, c.key) == "delete")
        review = len(chats) - keep - queued
        return f"всего {len(chats)} · оставить {keep} · в очереди {queued} · проверить {review}"

    def refresh_head(self, aid: str) -> None:
        h = self.heads.get(aid)
        acc = self.store.get_account(aid)
        if h is None or acc is None:
            return
        h.setText(1, f"Аккаунт {self.store.account_number(aid)}")
        h.setText(4, acc.name + (f"  ({acc.tg_name})" if acc.tg_name else ""))
        h.setText(5, self.head_text(aid))
        h.setToolTip(4, f"Профиль: {self.store.profile_path(acc)}\nTelegram id: {acc.tg_user_id or '—'}")

    def set_head_state(self, aid: str, text: str, color: str = "#8b95a9") -> None:
        h = self.heads.get(aid)
        if h is not None:
            h.setText(6, text)
            h.setForeground(6, QBrush(QColor(color)))

    def rebuild_tree(self) -> None:
        self._loading = True
        self.tree.setUpdatesEnabled(False)
        self.tree.clear()
        self.rows.clear()
        self.heads.clear()
        bold = QFont()
        bold.setBold(True)
        for acc in self.store.accounts:
            h = QTreeWidgetItem(self.tree)
            h.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            h.setData(0, ROLE, (acc.id, None))
            for c in range(len(COLS)):
                h.setFont(c, bold)
            self.heads[acc.id] = h
            self.refresh_head(acc.id)
            self.set_head_state(acc.id, "последнее сканирование: " + (acc.last_scan[:16].replace("T", " ") if acc.last_scan else "не выполнялось"))
            for c in self.store.chats(acc.id):
                self._add_chat_item(acc.id, c)
        self.tree.setUpdatesEnabled(True)
        self._loading = False
        self.tree.expandAll()
        self.apply_filters()

    def rebuild_account(self, aid: str) -> None:
        h = self.heads.get(aid)
        if h is None:
            return
        self._loading = True
        self.tree.setUpdatesEnabled(False)
        for k in [k for k in self.rows if k[0] == aid]:
            del self.rows[k]
        h.takeChildren()
        for c in self.store.chats(aid):
            self._add_chat_item(aid, c)
        self.tree.setUpdatesEnabled(True)
        self._loading = False
        self.refresh_head(aid)
        h.setExpanded(True)
        self.apply_filters()

    def _add_chat_item(self, aid: str, c) -> QTreeWidgetItem:
        it = QTreeWidgetItem(self.heads[aid])
        it.setData(0, ROLE, (aid, c.key))
        self.rows[(aid, c.key)] = it
        self.fill_item(it, aid, c)
        return it

    def fill_item(self, it: QTreeWidgetItem, aid: str, c) -> None:
        was = self._loading
        self._loading = True
        code, label, detail = plan.chat_state(self.store, aid, c)
        flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        if not c.protected:
            flags |= Qt.ItemFlag.ItemIsUserCheckable
        it.setFlags(flags)
        dec = self.store.decision(aid, c.key)
        it.setCheckState(0, CS.Checked if (dec == "keep" or c.protected) else (CS.Unchecked if dec == "delete" else CS.PartiallyChecked))
        sub = SUBTYPE.get(c.subtype, "")
        tname = TYPE_LABEL.get(c.type, c.type) + (f" · {sub}" if sub and c.type not in (CT.SAVED, CT.SERVICE) and c.subtype not in ("user_or_bot", "group_or_channel", "user", "bot") else "")
        if c.owner:
            tname += " · вы владелец"
        it.setText(1, f"Аккаунт {self.store.account_number(aid)}")
        it.setText(2, LIST_LABEL.get(c.list, c.list))
        it.setText(3, tname)
        it.setText(4, c.title)
        it.setText(5, c.preview)
        it.setText(6, label if code not in ("error", "skipped", "not_found") or not detail else f"{label}: {short(detail, 70)}")
        it.setToolTip(6, detail or label)
        it.setToolTip(4, f"{c.title}\nID: {c.peer_id if c.peer_id is not None else 'нет (чат не будет удалён)'}\nТип определён: {c.type_source or '—'}")
        it.setForeground(6, QBrush(QColor(STATE_COLORS.get(code, "#cfd6e4"))))
        self._loading = was

    def on_item_changed(self, item: QTreeWidgetItem, col: int) -> None:
        if self._loading or col != 0:
            return
        data = item.data(0, ROLE)
        if not data or data[1] is None:
            return
        aid, key = data
        st = item.checkState(0)
        self.store.set_decisions(aid, [key], "keep" if st == CS.Checked else ("delete" if st == CS.Unchecked else None))
        c = self.store.get_chat(aid, key)
        if c:
            self.fill_item(item, aid, c)
        self._dirty.add(aid)
        self._stats_dirty = True

    def sort_by(self, col: int) -> None:
        self._sort_order = (Qt.SortOrder.DescendingOrder if self._sort_order == Qt.SortOrder.AscendingOrder
                            else Qt.SortOrder.AscendingOrder)
        self._loading = True
        for h in self.heads.values():
            h.sortChildren(col, self._sort_order)
        self._loading = False

    # ============================================================ фильтры и массовые отметки
    def _match(self, aid: str, c) -> bool:
        t, l, st = self.f_type.currentData(), self.f_list.currentData(), self.f_state.currentData()
        if t == CT.SAVED:
            if c.type not in (CT.SAVED, CT.SERVICE):
                return False
        elif t and c.type != t:
            return False
        if l and c.list != l:
            return False
        if st and plan.chat_state(self.store, aid, c)[0] != st:
            return False
        words = self.f_text.text().casefold().split()
        if words:
            hay = f"{c.title} {c.preview} {c.username or ''}".casefold()
            return all(w in hay for w in words)
        return True

    def apply_filters(self) -> None:
        active = bool(self.f_text.text().strip()) or any(w.currentIndex() for w in (self.f_type, self.f_list, self.f_state))
        shown: dict[str, int] = {}
        for (aid, key), it in self.rows.items():
            c = self.store.get_chat(aid, key)
            ok = bool(c) and self._match(aid, c)
            it.setHidden(not ok)
            if ok:
                shown[aid] = shown.get(aid, 0) + 1
        for aid, h in self.heads.items():
            h.setHidden(active and not shown.get(aid))

    def scope_aids(self) -> list[str]:
        if self.cb_all.isChecked():
            return [a.id for a in self.store.accounts]
        cur = self.current_aid()
        return [cur] if cur else [a.id for a in self.store.accounts]

    def _apply_decision(self, pairs: list[tuple], value) -> None:
        by: dict[str, list] = {}
        for aid, key in pairs:
            by.setdefault(aid, []).append(key)
        for aid, keys in by.items():
            self.store.set_decisions(aid, keys, value)
            for k in keys:
                c, it = self.store.get_chat(aid, k), self.rows.get((aid, k))
                if c and it:
                    self.fill_item(it, aid, c)
            self.refresh_head(aid)
        self._stats_dirty = True

    def bulk(self, mode) -> None:
        scope = set(self.scope_aids())
        pairs = []
        for (aid, key), it in self.rows.items():
            c = self.store.get_chat(aid, key)
            if aid in scope and c and not c.protected and not it.isHidden():
                pairs.append((aid, key, c))
        if mode == "invert":
            keep = [(a, k) for a, k, _ in pairs if self.store.decision(a, k) == "delete"]
            dele = [(a, k) for a, k, _ in pairs if self.store.decision(a, k) == "keep"]
            self._apply_decision(keep, "keep")
            self._apply_decision(dele, "delete")
        else:
            self._apply_decision([(a, k) for a, k, _ in pairs], mode)

    def bulk_category(self, pred, value) -> None:
        scope = set(self.scope_aids())
        pairs = [(aid, key) for (aid, key) in self.rows
                 if aid in scope and (c := self.store.get_chat(aid, key)) and not c.protected and pred(c)]
        self._apply_decision(pairs, value)

    # ============================================================ выбор аккаунта и контекстное меню
    def current_aid(self) -> str | None:
        it = self.tree.currentItem()
        if it is not None:
            data = it.data(0, ROLE)
            if data:
                return data[0]
        return self.store.accounts[0].id if len(self.store.accounts) == 1 else None

    def need_account(self) -> str | None:
        aid = self.current_aid()
        if aid is None:
            QMessageBox.information(self, APP_NAME, "Выберите аккаунт в таблице.")
        return aid

    def on_context(self, pos) -> None:
        it = self.tree.itemAt(pos)
        if it is None:
            return
        data = it.data(0, ROLE)
        if not data:
            return
        aid, key = data
        m = QMenu(self)
        busy = self.orch.busy
        if key is None:
            for text, fn in [("Открыть профиль (вход вручную)", lambda: self.act_open_profile(aid)),
                             ("Восстановить профиль", lambda: self.act_restore(aid)),
                             ("Сканировать", lambda: self.run_scan([aid])),
                             ("Очистить только этот аккаунт…", lambda: self.act_cleanup(False, [aid])),
                             ("Переименовать…", lambda: self.act_rename(aid)),
                             ("Выше в порядке обработки", lambda: self.act_move(aid, -1)),
                             ("Ниже в порядке обработки", lambda: self.act_move(aid, 1)),
                             ("Удалить из списка (профиль останется на диске)…", lambda: self.act_remove(aid))]:
                a = m.addAction(text)
                a.setEnabled(not busy)
                a.triggered.connect(lambda _=False, f=fn: f())
        else:
            sel = [i for i in self.tree.selectedItems() if i.data(0, ROLE) and i.data(0, ROLE)[1]] or [it]
            pairs = [i.data(0, ROLE) for i in sel]
            for text, val in [("Оставить выбранные", "keep"), ("Отправить в очередь выбранные", "delete"),
                              ("Сбросить решение", None)]:
                m.addAction(text).triggered.connect(lambda _=False, v=val: self._apply_decision(
                    [p for p in pairs if not self.store.get_chat(*p).protected], v))
        m.exec(self.tree.viewport().mapToGlobal(pos))

    # ============================================================ действия
    def run_scan(self, aids: list[str]) -> None:
        try:
            self.orch.start_scan(aids)
        except RuntimeError as e:
            QMessageBox.warning(self, APP_NAME, str(e))

    def act_scan_selected(self) -> None:
        aid = self.need_account()
        if aid:
            self.run_scan([aid])

    def act_scan_all(self) -> None:
        if not self.store.accounts:
            QMessageBox.information(self, APP_NAME, "Сначала добавьте профиль.")
            return
        self.run_scan([a.id for a in self.store.accounts])

    def act_add(self) -> None:
        name, ok = QInputDialog.getText(self, "Добавить профиль", "Название аккаунта (для вас):")
        if not ok or not name.strip():
            return
        try:
            acc = self.store.add_account(name.strip())
        except ValueError as e:
            QMessageBox.warning(self, APP_NAME, str(e))
            return
        self.rebuild_tree()
        r = QMessageBox.question(self, APP_NAME, "Открыть окно браузера, чтобы войти в этот аккаунт Telegram?")
        if r == QMessageBox.StandardButton.Yes:
            self.act_open_profile(acc.id)

    def act_open_profile(self, aid=None) -> None:
        aid = aid if isinstance(aid, str) else self.need_account()
        if not aid:
            return
        try:
            self.orch.open_profile(aid)
        except RuntimeError as e:
            QMessageBox.warning(self, APP_NAME, str(e))

    def act_restore(self, aid=None) -> None:
        aid = aid if isinstance(aid, str) else self.need_account()
        if not aid:
            return
        r = QMessageBox.question(self, APP_NAME, "Закрыть окна Chrome, использующие этот профиль, и убрать файлы блокировки?\n"
                                 "Данные входа в Telegram не затрагиваются.")
        if r == QMessageBox.StandardButton.Yes:
            try:
                QMessageBox.information(self, APP_NAME, self.orch.restore_profile(aid))
            except RuntimeError as e:
                QMessageBox.warning(self, APP_NAME, str(e))

    def act_rename(self, aid: str) -> None:
        name, ok = QInputDialog.getText(self, "Переименовать", "Название:", text=self.store.account_name(aid))
        if ok and name.strip():
            self.store.update_account(aid, name=name.strip())
            self.refresh_head(aid)

    def act_move(self, aid: str, d: int) -> None:
        self.store.move_account(aid, d)
        self.rebuild_tree()

    def act_remove(self, aid: str) -> None:
        r = QMessageBox.question(self, APP_NAME, f"Убрать «{self.store.account_name(aid)}» из списка?\n"
                                 "Папка профиля на диске остаётся (повторный вход не потребуется, если добавить её снова вручную).")
        if r == QMessageBox.StandardButton.Yes:
            self.store.remove_account(aid)
            self.rebuild_tree()

    def act_cleanup(self, only_errors: bool = False, aids=None) -> None:
        if self.orch.busy:
            return
        if not self.store.accounts:
            QMessageBox.information(self, APP_NAME, "Сначала добавьте профиль и выполните сканирование.")
            return
        cur = self.current_aid()
        dlg = CleanupDialog(self.store, self, aids=aids or ([cur] if cur else None), only_errors=only_errors)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        o = dlg.options()
        self.store.settings.pause_between_accounts = o["pause"]
        self._notified = False
        try:
            self.orch.start_cleanup(dlg.aids(), include_undecided=o["include_undecided"], only_errors=o["only_errors"],
                                    dry_run=o["dry_run"], skip_preflight=o["skip_preflight"])
        except RuntimeError as e:
            QMessageBox.warning(self, APP_NAME, str(e))

    def act_resume(self) -> None:
        if self.orch.busy:
            self.orch.resume()
        else:
            self.check_recovery(force=True)

    def act_stop(self) -> None:
        if self.orch.ctl.stopping:
            r = QMessageBox.question(self, APP_NAME, "Остановить немедленно, не дожидаясь конца шага?\nОперация в процессе "
                                     "будет проверена при продолжении очереди.")
            if r == QMessageBox.StandardButton.Yes:
                self.orch.stop(force=True)
        else:
            self.orch.stop()
            self.status.showMessage("Остановка после текущего безопасного шага…")

    def act_export(self) -> None:
        path, flt = QFileDialog.getSaveFileName(self, "Экспорт отчёта", str(self.home / "exports" / "report"),
                                                "Текст (*.txt);;CSV (*.csv);;JSON (*.json)")
        if not path:
            return
        aids = [a.id for a in self.store.accounts]
        suffix = Path(path).suffix.lower()
        fn = {".csv": reports.export_csv, ".json": reports.export_json}.get(suffix, reports.export_txt)
        if not suffix:
            path += ".txt"
        out = fn(self.store, aids, path)
        QMessageBox.information(self, APP_NAME, f"Отчёт сохранён:\n{out}")

    def act_open_diagnostics(self) -> None:
        """Папка, куда программа сохраняет список пунктов меню, DOM-фрагмент и снимок, если не нашла нужное действие."""
        d = self.home / "diagnostics"
        d.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(d)))

    def act_backup(self) -> None:
        p = self.store.backup("manual")
        QMessageBox.information(self, APP_NAME, f"Резервная копия данных:\n{p}" if p else "Не удалось создать копию.")

    def act_settings(self) -> None:
        dlg = SettingsDialog(self.store.settings, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            dlg.apply()
            self.store.save_settings()
            self.apply_theme()

    def act_import_v4(self) -> None:
        root = legacy.detect(None)
        if root is None:
            d = QFileDialog.getExistingDirectory(self, "Папка данных v4.19 (TelegramCleanerWeb)")
            if not d:
                return
            root = legacy.detect(d)
            if root is None:
                QMessageBox.warning(self, APP_NAME, "В этой папке нет данных v4.19 (accounts.json).")
                return
        r = QMessageBox.question(self, APP_NAME, f"Импортировать аккаунты и отметки из v4.19?\n{root}\n\nПрофили останутся на "
                                 "месте, повторный вход не потребуется. Отметки станут подсказками после первого сканирования.")
        if r == QMessageBox.StandardButton.Yes:
            rep = legacy.import_v4(self.store, root)
            self.rebuild_tree()
            QMessageBox.information(self, APP_NAME, f"Импортировано аккаунтов: {rep.get('accounts', 0)}, подсказок: {rep.get('hints', 0)}.")

    def act_about(self) -> None:
        QMessageBox.information(self, APP_NAME, f"{APP_NAME} {VERSION}\n\nДанные хранятся локально: {self.home}\n"
                                "Профили браузера и вход в Telegram никуда не отправляются.")

    def check_recovery(self, force: bool = False) -> None:
        rec = plan.needs_recovery(self.store)
        if not rec:
            if force:
                QMessageBox.information(self, APP_NAME, "Незавершённой очереди нет.")
            return
        r = QMessageBox.question(self, APP_NAME, f"Найдена незавершённая очередь очистки (осталось диалогов: {rec['remaining']}).\n"
                                 "Продолжить с сохранённого состояния? Выполненные удаления повторяться не будут, "
                                 "прерванные сначала проверяются.")
        if r == QMessageBox.StandardButton.Yes:
            try:
                self.orch.resume_queue()
            except RuntimeError as e:
                QMessageBox.warning(self, APP_NAME, str(e))

    # ============================================================ состояние кнопок
    def set_running(self, running: bool, paused: bool = False) -> None:
        for a in self.start_actions:
            a.setEnabled(not running)
        # Prevent a Keep/Queue decision from changing after a cleanup plan is frozen.
        self.tree.setEnabled(not running)
        for w in getattr(self, "mark_widgets", []):
            w.setEnabled(not running)
        kind = self.orch.kind
        work = running and kind in ("scan", "cleanup")
        self.a_pause.setEnabled(work and not paused)
        self.a_resume.setEnabled((running and paused) or (not running and bool(plan.needs_recovery(self.store))))
        self.a_stop.setEnabled(running)
        self.a_skip.setEnabled(running and kind == "cleanup")
        self.a_restart.setEnabled(work)

    # ============================================================ события от рабочего потока
    def pump(self) -> None:
        for ev in self.bus.drain(500):
            try:
                self.handle(ev)
            except Exception as e:  # ошибка отрисовки не должна ронять программу
                self.log.appendPlainText(f"[интерфейс] {type(e).__name__}: {e}")
        for aid in list(self._dirty):
            self.refresh_head(aid)
        self._dirty.clear()
        if self._stats_dirty and time.monotonic() - self._stats_t > 0.6:
            self.refresh_stats()

    def handle(self, ev) -> None:
        k, aid, d = ev.kind, ev.account_id, ev.data
        if k == "log":
            color = LOG_COLORS.get(d.get("level", "info"), "#cfd6e4")
            row = f'<span style="color:{color}">{html.escape(d["line"])}</span>'
            self.log.appendHtml(row)
            self.feed.appendHtml(row)
        elif k == "chat_found":
            c = self.store.get_chat(aid, d["chat"]["key"])
            if c is None or aid not in self.heads:
                return
            it = self.rows.get((aid, c.key))
            if it is None:
                it = self._add_chat_item(aid, c)
                it.setHidden(not self._match(aid, c))
            else:
                self.fill_item(it, aid, c)
            self._dirty.add(aid)
        elif k == "item_update":
            c, it = self.store.get_chat(aid, d.get("key")), self.rows.get((aid, d.get("key")))
            if c and it:
                self.fill_item(it, aid, c)
            self._dirty.add(aid)
            self._stats_dirty = True
        elif k == "stage":
            self.on_stage(aid, d)
        elif k == "scan_progress":
            self.status.showMessage(f"Аккаунт {self.store.account_number(aid)}: {LIST_LABEL.get(d['lst'], d['lst'])} — найдено {d['count']}")
        elif k == "scan_done":
            self.rebuild_account(aid)
            if d.get("complete"):
                self.set_head_state(aid, f"просканирован: основной {d['main']}, архив {d['archive']}", "#6fcf97")
            else:
                self.set_head_state(aid, f"НЕПОЛНО: основной {d['main']}, архив {d['archive']}", "#ff6b6b")
            self._stats_dirty = True
        elif k == "account_state":
            txt = {"running": "работает…", "done": "готово", "skipped": "пропущен: " + short(d.get("error", ""), 60)}.get(d["state"], d["state"])
            self.set_head_state(aid, txt, {"running": "#ff9f43", "done": "#6fcf97"}.get(d["state"], "#ff6b6b"))
        elif k == "account_updated":
            self.refresh_head(aid)
        elif k == "job_started":
            self.set_running(True)
            self.tabs.setCurrentIndex(0)
            self.status.showMessage({"scan": "Сканирование…", "cleanup": "Очистка…", "login": "Окно профиля открыто"}.get(d["job"], "Работа…"))
        elif k == "job_finished":
            self.set_running(False)
            self.refresh_stats()
            self.refresh_history()
            for a in self.store.accounts:
                self.refresh_head(a.id)
            self.status.showMessage("Готово." if d["ok"] else f"Остановлено: {d['error']}")
            if not d["ok"] and d["error"] and d["error"] != "Остановлено пользователем" and d["job"] != "login":
                QMessageBox.warning(self, APP_NAME, d["error"])
        elif k == "profile_error":
            self.orch.answer_profile_error(ask_profile_error(self, d["reason"], d["restartable"]))
        elif k == "need_login":
            self.status.showMessage("Войдите в Telegram в открытом окне браузера (QR-код или номер телефона)…")
            self.notify("Нужен вход в аккаунт Telegram. Окно браузера открыто.")
        elif k == "paused":
            self.set_running(True, paused=True)
            self.status.showMessage(d.get("reason", "Пауза") + " — нажмите ПРОДОЛЖИТЬ")
            self.notify(d.get("reason", "Пауза"))
        elif k == "resumed":
            self.set_running(True, paused=False)
        elif k == "run_finished":
            self.on_run_finished(d)
        elif k == "stats":
            self._stats_dirty = True

    def on_stage(self, aid: str, d: dict) -> None:
        self.stage_list.setCurrentRow(d["idx"])
        st = plan.account_stats(self.store, aid)
        done = st["deleted_personal"] + st["deleted_bots"] + st["left_groups"] + st["left_channels"]
        left = st["remaining"]
        self.l_acc.setText(f"Аккаунт {self.store.account_number(aid)} — {self.store.account_name(aid)}")
        self.l_chat.setText(d.get("title") or "—")
        it = self.store.queue_item(aid, d.get("key")) if d.get("key") else None
        self.l_op.setText(ACTION_LABEL.get(self._last_action(aid, d.get("key")), "—"))
        self.l_counts.setText(f"обработано: {done} · осталось: {left} · ошибок: {st['errors']} · пропущено: {st['skipped']}")
        self.progress.setMaximum(max(1, done + left))
        self.progress.setValue(done)

    def _last_action(self, aid: str, key) -> str:
        c = self.store.get_chat(aid, key) if key else None
        if not c:
            return ""
        return {CT.PERSONAL: "delete_chat", CT.BOT: "delete_chat", CT.GROUP: "leave_group", CT.CHANNEL: "leave_channel"}.get(c.type, "")

    def on_run_finished(self, d: dict) -> None:
        st = d.get("stats", {})
        dry = d.get("mode") == "dry_run"
        text = (f"{'Тестовый прогон' if dry else 'Очистка'} завершена.\nУдалено личных чатов: {st.get('deleted_personal', 0)}, "
                f"ботов: {st.get('deleted_bots', 0)}\nПокинуто групп: {st.get('left_groups', 0)}, каналов: {st.get('left_channels', 0)}\n"
                f"Проверено без удаления: {st.get('dry_ok', 0)}\nПропущено: {st.get('skipped', 0)}, ошибок: {st.get('errors', 0)}, "
                f"осталось: {st.get('remaining', 0)}")
        self.notify(text.splitlines()[0])
        if QApplication.platformName() != "offscreen":
            QApplication.beep()
            QApplication.alert(self)
            QMessageBox.information(self, APP_NAME, text)

    def notify(self, text: str) -> None:
        if self.tray is not None:
            self.tray.show()
            self.tray.showMessage(APP_NAME, text, QSystemTrayIcon.MessageIcon.Information, 6000)

    # ============================================================ статистика и история
    def refresh_stats(self) -> None:
        self._stats_dirty, self._stats_t = False, time.monotonic()
        keys = [k for k, _ in plan.STAT_LABELS]
        self.stats.setColumnCount(1 + len(keys))
        self.stats.setHorizontalHeaderLabels(["Аккаунт"] + [lab for _, lab in plan.STAT_LABELS])
        self.stats.setRowCount(0)
        accs = [a.id for a in self.store.accounts]
        rows = [(f"Аккаунт {self.store.account_number(a)} — {self.store.account_name(a)}", plan.account_stats(self.store, a)) for a in accs]
        rows.append(("Итого по всем аккаунтам", plan.overall_stats(self.store, accs)))
        for name, st in rows:
            r = self.stats.rowCount()
            self.stats.insertRow(r)
            self.stats.setItem(r, 0, QTableWidgetItem(name))
            for i, k in enumerate(keys, 1):
                self.stats.setItem(r, i, QTableWidgetItem(str(st.get(k, 0))))
        self.stats.resizeColumnsToContents()

    def refresh_history(self) -> None:
        items = self.store.read_history()[-500:][::-1]
        self.hist.setRowCount(len(items))
        res = {"done": "Выполнено", "dry_ok": "Проверено", "skipped": "Пропущено", "error": "Ошибка", "retry": "Не подтверждено"}
        for r, h in enumerate(items):
            vals = [h.get("ts", "")[:19].replace("T", " "), f"Аккаунт {h.get('account', '')}", h.get("title", ""),
                    TYPE_LABEL.get(h.get("type"), h.get("type") or ""), LIST_LABEL.get(h.get("list"), h.get("list") or ""),
                    ACTION_LABEL.get(h.get("action"), h.get("action") or ""), res.get(h.get("result"), h.get("result", "")),
                    h.get("stage", ""), h.get("reason", "")]
            for c, v in enumerate(vals):
                self.hist.setItem(r, c, QTableWidgetItem(str(v)))

    # ============================================================ закрытие
    def closeEvent(self, e) -> None:
        if self.orch.busy:
            r = QMessageBox.question(self, APP_NAME, "Идёт работа. Остановить и выйти?\nСостояние очереди сохранено — "
                                     "продолжить можно при следующем запуске.")
            if r != QMessageBox.StandardButton.Yes:
                e.ignore()
                return
            self.orch.stop(force=True)
            if self.orch.thread:
                self.orch.thread.join(timeout=8)
        self.store.flush_chats(force=True)
        e.accept()
