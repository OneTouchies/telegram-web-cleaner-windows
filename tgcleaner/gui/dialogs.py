"""Диалоги: настройки, предпросмотр очереди очистки, решение при ошибке профиля."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout, QHBoxLayout,
                               QHeaderView, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPushButton,
                               QSpinBox, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from .. import plan
from ..models import TYPE_LABEL
from ..settings import Settings

# (поле, подпись, тип, мин, макс)
FIELDS = [
    ("startup_wait_sec", "Ожидание после открытия Telegram Web, с (ТЗ: 15)", "float", 0, 120),
    ("poll_interval_sec", "Повторное чтение той же области после удаления, с (ТЗ: 3)", "float", 0.2, 30),
    ("skip_interval_sec", "Пауза после пропуска сохранённой строки, с", "float", 0.05, 30),
    ("action_delay_sec", "Пауза перед необратимым шагом, с", "float", 0, 30),
    ("disappear_timeout_sec", "Сколько ждать исчезновения строки, с", "float", 2, 120),
    ("disappear_recheck_sec", "Повторная проверка, если строка осталась, с", "float", 0, 120),
    ("max_passes", "Максимум проходов по одному списку", "int", 1, 10),
    ("max_consecutive_errors", "Остановить профиль после ошибок подряд", "int", 1, 50),
    ("strict_popup_title_check", "Название чата должно совпасть в окне подтверждения", "bool", 0, 0),
    ("probe_types_if_needed", "Определять тип по контекстному меню, если Web K его не отдаёт", "bool", 0, 0),
    ("header_menu_fallback", "Искать действие в меню открытого чата, если его нет в контекстном меню", "bool", 0, 0),
    ("diagnostics_keep", "Сколько отчётов диагностики меню хранить в папке diagnostics", "int", 5, 1000),
    ("verify_after_cleanup", "Проверять списки после очистки", "bool", 0, 0),
    ("pause_between_accounts", "Пауза между аккаунтами (по умолчанию)", "bool", 0, 0),
    ("include_undecided_default", "Включать «Требует проверки» в очередь по умолчанию", "bool", 0, 0),
    ("headless", "Скрытый браузер (вход в аккаунт в таком режиме невозможен)", "bool", 0, 0),
    ("chrome_path", "Путь к chrome.exe (пусто — найти автоматически; bundled — Chromium Playwright)", "str", 0, 0),
    ("start_url", "Адрес Telegram Web K", "str", 0, 0),
]


class SettingsDialog(QDialog):
    def __init__(self, s: Settings, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Настройки")
        self.s = s
        self.w: dict[str, QWidget] = {}
        form = QFormLayout()
        for name, label, kind, lo, hi in FIELDS:
            cur = getattr(s, name)
            if kind == "float":
                w = QDoubleSpinBox(); w.setRange(lo, hi); w.setDecimals(2); w.setSingleStep(0.5); w.setValue(cur)
            elif kind == "int":
                w = QSpinBox(); w.setRange(int(lo), int(hi)); w.setValue(int(cur))
            elif kind == "bool":
                w = QCheckBox(); w.setChecked(bool(cur))
            else:
                w = QLineEdit(str(cur))
            self.w[name] = w
            form.addRow(label, w)
        self.on_err = QComboBox()
        self.on_err.addItems(["Спрашивать", "Остановить всё", "Пропустить аккаунт и записать причину"])
        self.on_err.setCurrentIndex({"ask": 0, "stop": 1, "skip": 2}.get(s.on_profile_error, 0))
        form.addRow("При ошибке профиля", self.on_err)
        self.theme = QComboBox()
        self.theme.addItems(["Тёмная", "Светлая"])
        self.theme.setCurrentIndex(0 if s.theme == "dark" else 1)
        form.addRow("Тема", self.theme)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addLayout(form)
        lay.addWidget(bb)
        self.resize(720, 640)

    def apply(self) -> None:
        for name, _, kind, _, _ in FIELDS:
            w = self.w[name]
            val = w.isChecked() if kind == "bool" else (w.text().strip() if kind == "str" else w.value())
            setattr(self.s, name, val)
        self.s.on_profile_error = ("ask", "stop", "skip")[self.on_err.currentIndex()]
        self.s.theme = "dark" if self.theme.currentIndex() == 0 else "light"
        self.s.clamp()


class CleanupDialog(QDialog):
    """Предпросмотр очереди: что будет удалено, что сохранено, что требует проверки. Порядок аккаунтов настраивается."""

    def __init__(self, store, parent=None, aids=None, only_errors=False):
        super().__init__(parent)
        self.store = store
        self.setWindowTitle("Очистка: предпросмотр очереди")
        s = store.settings
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("Отметка «оставить» защищает диалог. Диалоги без решения («Требует проверки») по умолчанию "
                             "не удаляются. Удаление и выход из чатов необратимы: начните с тестового прогона."))
        lay.itemAt(0).widget().setWordWrap(True)
        top = QHBoxLayout()
        self.lst = QListWidget()
        self.lst.setMaximumWidth(300)
        chosen = set(aids) if aids else {a.id for a in store.accounts}
        for a in store.accounts:
            it = QListWidgetItem(f"Аккаунт {store.account_number(a.id)} — {a.name}")
            it.setData(Qt.ItemDataRole.UserRole, a.id)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Checked if a.id in chosen else Qt.CheckState.Unchecked)
            self.lst.addItem(it)
        top.addWidget(self.lst)
        btns = QVBoxLayout()
        up, down = QPushButton("▲ Выше"), QPushButton("▼ Ниже")
        up.clicked.connect(lambda: self._move(-1))
        down.clicked.connect(lambda: self._move(1))
        btns.addWidget(QLabel("Порядок обработки:"))
        btns.addWidget(up)
        btns.addWidget(down)
        btns.addStretch(1)
        top.addLayout(btns)
        opts = QVBoxLayout()
        self.cb_und = QCheckBox("Включить «Требует проверки» (диалоги без решения)")
        self.cb_und.setChecked(s.include_undecided_default)
        self.cb_err = QCheckBox("Только ошибки прошлого запуска")
        self.cb_err.setChecked(only_errors)
        self.cb_dry = QCheckBox("Тестовый прогон: пройти весь путь, но нажать «Отмена» в окне подтверждения")
        self.cb_fast = QCheckBox("Быстрая очистка: пропустить повторную предпроверку")
        self.cb_fast.setToolTip("Не запускать новое полное сканирование перед очисткой. Используется последний завершённый скан и уже собранная очередь.")
        self.cb_pause = QCheckBox("Пауза между аккаунтами")
        self.cb_pause.setChecked(s.pause_between_accounts)
        for w in (self.cb_und, self.cb_err, self.cb_dry, self.cb_fast, self.cb_pause):
            opts.addWidget(w)
            w.stateChanged.connect(self.refresh)
        opts.addStretch(1)
        top.addLayout(opts, 1)
        lay.addLayout(top)
        self.lst.itemChanged.connect(self.refresh)
        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(["Аккаунт", "Найдено", "Сохранено", "Будет обработано", "Требует проверки",
                                              "Недоступно для очистки", "По типам"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        lay.addWidget(self.table, 1)
        self.summary = QLabel()
        self.summary.setObjectName("big")
        lay.addWidget(self.summary)
        self.readiness = QLabel()
        self.readiness.setWordWrap(True)
        self.readiness.setObjectName("muted")
        lay.addWidget(self.readiness)
        bb = QHBoxLayout()
        self.ok = QPushButton("Начать")
        self.ok.setObjectName("primary")
        cancel = QPushButton("Отмена")
        self.ok.clicked.connect(self._go)
        cancel.clicked.connect(self.reject)
        bb.addStretch(1)
        bb.addWidget(cancel)
        bb.addWidget(self.ok)
        lay.addLayout(bb)
        self.resize(980, 620)
        self.refresh()

    def _move(self, d: int) -> None:
        r = self.lst.currentRow()
        if r < 0 or not 0 <= r + d < self.lst.count():
            return
        it = self.lst.takeItem(r)
        self.lst.insertItem(r + d, it)
        self.lst.setCurrentRow(r + d)
        self.refresh()

    def aids(self) -> list[str]:
        return [self.lst.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.lst.count())
                if self.lst.item(i).checkState() == Qt.CheckState.Checked]

    def options(self) -> dict:
        return dict(include_undecided=self.cb_und.isChecked(), only_errors=self.cb_err.isChecked(),
                    dry_run=self.cb_dry.isChecked(), pause=self.cb_pause.isChecked(),
                    skip_preflight=self.cb_fast.isChecked())

    def refresh(self, *_) -> None:
        o = self.options()
        res = plan.preview(self.store, self.aids(), o["include_undecided"], o["only_errors"])
        self.table.setRowCount(0)
        for aid, row in res["accounts"].items():
            r = self.table.rowCount()
            self.table.insertRow(r)
            bt = ", ".join(f"{TYPE_LABEL.get(t, t)}: {n}" for t, n in row["by_type"].items())
            vals = [f"Аккаунт {self.store.account_number(aid)} — {self.store.account_name(aid)}", row["found"], row["kept"],
                    row["to_delete"], row["undecided"], row["blocked"], bt]
            for c, v in enumerate(vals):
                self.table.setItem(r, c, QTableWidgetItem(str(v)))
        t = res["total"]
        self.total = t["to_delete"]
        incomplete = [self.store.account_number(aid) for aid in self.aids() if not plan.scan_is_complete(self.store, aid)]
        self.summary.setText(f"Будет обработано: {t['to_delete']} · сохранено: {t['kept']} · требуют проверки: {t['undecided']}")
        if incomplete:
            self.readiness.setText(
                "Очистка заблокирована: нет полного подтверждённого сканирования основного списка и архива "
                f"для аккаунтов: {', '.join(map(str, incomplete))}. Сначала выполните «Сканировать все»."
            )
        else:
            if o["skip_preflight"]:
                self.readiness.setText(
                    "БЫСТРЫЙ РЕЖИМ: повторное полное сканирование перед очисткой пропускается. Будет использован "
                    "последний завершённый скан и уже собранная очередь; новые диалоги, появившиеся после него, "
                    "не будут добавлены в этот запуск. Проверка ID строки, отметки «оставить», типа действия и "
                    "окна подтверждения остаётся включённой."
                )
            else:
                self.readiness.setText(
                    "Все выбранные профили просканированы полностью. Перед первым действием программа повторно "
                    "проверит очередь; если данные изменились, потребуется новый предпросмотр."
                )
        self.ok.setEnabled(self.total > 0 and not incomplete)
        self.ok.setText("Начать тестовый прогон" if o["dry_run"] else
                         ("Начать быструю очистку" if o["skip_preflight"] else "Начать очистку"))

    def _go(self) -> None:
        if not self.options()["dry_run"]:
            if self.options()["skip_preflight"]:
                title = "Подтверждение быстрой очистки"
                message = (f"Будет удалено или покинуто диалогов: {self.total}.\n\n"
                           "Повторная предпроверка пропускается: программа будет работать по уже собранному списку. "
                           "Новые диалоги, появившиеся после сканирования, останутся нетронутыми.\n\n"
                           "Действия Telegram нельзя отменить. Продолжить?")
            else:
                title = "Подтверждение"
                message = (f"Будет удалено или покинуто диалогов: {self.total}.\n"
                           "Это нельзя отменить. Продолжить?")
            r = QMessageBox.warning(self, title, message,
                                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                    QMessageBox.StandardButton.No)
            if r != QMessageBox.StandardButton.Yes:
                return
        self.accept()


def ask_profile_error(parent, reason: str, restartable: bool) -> str:
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Warning)
    box.setWindowTitle("Ошибка профиля")
    box.setText("Работа с профилем остановлена.\n\n" + reason)
    b_restart = box.addButton("Перезапустить профиль", QMessageBox.ButtonRole.AcceptRole) if restartable else None
    b_skip = box.addButton("Пропустить аккаунт", QMessageBox.ButtonRole.DestructiveRole)
    b_stop = box.addButton("Остановить всё", QMessageBox.ButtonRole.RejectRole)
    box.exec()
    c = box.clickedButton()
    return "restart" if (b_restart is not None and c is b_restart) else ("skip" if c is b_skip else "stop")
