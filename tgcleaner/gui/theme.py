"""Тёмная и светлая темы оформления (Qt stylesheet) и цвета статусов."""

DARK = """
QWidget { background:#14181f; color:#e6e9ef; font-family:'Segoe UI',sans-serif; font-size:13px; }
QMainWindow, QDialog { background:#14181f; }
QTreeWidget, QTableWidget, QPlainTextEdit, QListWidget, QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox
 { background:#1b212b; border:1px solid #2a3240; border-radius:6px; selection-background-color:#2f5fd0; selection-color:#fff; }
QTreeWidget::item { padding:2px 0; }
QHeaderView::section { background:#202735; color:#aab3c5; padding:5px 6px; border:0; border-right:1px solid #2a3240; }
QPushButton, QToolButton { background:#263044; border:1px solid #33405a; border-radius:6px; padding:6px 12px; }
QPushButton:hover, QToolButton:hover { background:#2f3c56; }
QPushButton:disabled, QToolButton:disabled { color:#6d778a; background:#1a202c; border-color:#252d3c; }
QPushButton#danger { background:#7d2a2a; border-color:#a83b3b; }
QPushButton#primary { background:#2f5fd0; border-color:#4676ea; }
QToolBar { background:#10141a; border:0; spacing:6px; padding:4px; }
QTabWidget::pane { border:1px solid #2a3240; top:-1px; }
QTabBar::tab { background:#1a202c; padding:7px 16px; border-top-left-radius:6px; border-top-right-radius:6px; margin-right:2px; }
QTabBar::tab:selected { background:#2a3550; }
QStatusBar { background:#10141a; }
QMenuBar, QMenu { background:#1b212b; } QMenu::item { padding:5px 22px; } QMenu::item:selected { background:#2f5fd0; }
QProgressBar { border:1px solid #2a3240; border-radius:5px; text-align:center; height:16px; }
QProgressBar::chunk { background:#2f9d5f; border-radius:4px; }
QCheckBox::indicator { width:15px; height:15px; border:1px solid #6d778a; border-radius:3px; background:#1b212b; }
QCheckBox::indicator:checked { background:#2f5fd0; border-color:#4676ea; }
QLabel#big { font-size:16px; font-weight:600; }
QLabel#muted { color:#8b95a9; }
QGroupBox { border:1px solid #2a3240; border-radius:6px; margin-top:10px; padding-top:8px; }
QGroupBox::title { subcontrol-origin:margin; left:10px; color:#aab3c5; }
"""

LIGHT = """
QWidget { background:#f4f6fa; color:#1c2230; font-family:'Segoe UI',sans-serif; font-size:13px; }
QTreeWidget, QTableWidget, QPlainTextEdit, QListWidget, QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox
 { background:#ffffff; border:1px solid #cfd6e4; border-radius:6px; selection-background-color:#2f5fd0; selection-color:#fff; }
QHeaderView::section { background:#e6eaf2; color:#46506a; padding:5px 6px; border:0; border-right:1px solid #cfd6e4; }
QPushButton, QToolButton { background:#e9edf5; border:1px solid #c3cbdc; border-radius:6px; padding:6px 12px; }
QPushButton:hover, QToolButton:hover { background:#dde3ef; }
QPushButton:disabled, QToolButton:disabled { color:#9aa3b5; background:#eef1f6; }
QPushButton#danger { background:#e86a6a; color:#fff; border-color:#cc4b4b; }
QPushButton#primary { background:#2f5fd0; color:#fff; border-color:#2a52b3; }
QToolBar { background:#e9edf5; border:0; spacing:6px; padding:4px; }
QTabBar::tab { background:#e3e8f1; padding:7px 16px; border-top-left-radius:6px; border-top-right-radius:6px; margin-right:2px; }
QTabBar::tab:selected { background:#ffffff; }
QProgressBar { border:1px solid #cfd6e4; border-radius:5px; text-align:center; height:16px; }
QProgressBar::chunk { background:#2f9d5f; border-radius:4px; }
QCheckBox::indicator { width:15px; height:15px; border:1px solid #8892a8; border-radius:3px; background:#ffffff; }
QCheckBox::indicator:checked { background:#2f5fd0; border-color:#2a52b3; }
QLabel#big { font-size:16px; font-weight:600; }
QLabel#muted { color:#667088; }
"""

STATE_COLORS = {  # код состояния из plan.chat_state -> цвет текста статуса
    "kept": "#3fb868", "protected": "#8b95a9", "review": "#e0a43a", "queued": "#5b9cf5", "processing": "#ff9f43",
    "done": "#6fcf97", "error": "#ff6b6b", "skipped": "#a0a7b8", "not_found": "#a0a7b8", "dry_ok": "#4fd1c5",
}
LOG_COLORS = {"info": "#cfd6e4", "warn": "#e0a43a", "error": "#ff6b6b"}
