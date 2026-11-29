import json
import threading

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)


def formatted(value):
    return json.dumps(value, ensure_ascii=False, indent=2, default=str)


class TaskThread(QThread):
    progress = Signal(str)

    def __init__(self, work, parent):
        super().__init__(parent)
        self.work = work
        self.cancel = threading.Event()
        self.value = None
        self.error = None

    def run(self):
        try:
            self.value = self.work(self.cancel.is_set, self.progress.emit)
        except Exception as exc:
            self.error = str(exc) or type(exc).__name__


def page(title):
    widget = QWidget()
    layout = QVBoxLayout(widget)
    layout.setContentsMargins(28, 22, 28, 18)
    layout.setSpacing(12)
    heading = QLabel(title)
    heading.setObjectName("heading")
    layout.addWidget(heading)
    return widget, layout


def group(parent, title):
    frame = QGroupBox(title)
    layout = QVBoxLayout(frame)
    layout.setSpacing(8)
    parent.addWidget(frame)
    return layout


def row(layout, *widgets):
    line = QHBoxLayout()
    for widget in widgets:
        line.addWidget(widget)
    line.addStretch()
    layout.addLayout(line)


def button(label, callback, primary=False):
    control = QPushButton(label)
    control.setCursor(Qt.CursorShape.PointingHandCursor)
    if primary:
        control.setProperty("primary", True)
    control.clicked.connect(lambda: callback())
    return control


def viewer():
    widget = QPlainTextEdit()
    widget.setReadOnly(True)
    widget.setMaximumBlockCount(2500)
    return widget


def spin(low, high, value):
    box = QSpinBox()
    box.setRange(low, high)
    box.setValue(value)
    return box


STYLE = """
QMainWindow, QWidget#body { background: #f5f7fa; }
QWidget { color: #162b35; font-size: 10pt; }
QFrame#rail { background: #193844; border: none; }
QLabel#brand { color: white; font-size: 24pt; font-weight: bold; padding: 18px 12px; }
QListWidget#navigation { background: transparent; border: none; color: #ddebed; outline: 0; }
QListWidget#navigation::item { padding: 12px 10px; margin: 2px 4px; border-radius: 5px; }
QListWidget#navigation::item:selected { background: #34626d; color: white; }
QLabel#heading { font-size: 20pt; font-weight: bold; margin-bottom: 6px; }
QGroupBox { background: white; border: 1px solid #d7e0e5; border-radius: 7px;
            padding: 14px 11px 9px; margin-top: 10px; }
QGroupBox::title { subcontrol-origin: margin; left: 14px; padding: 0 4px; font-weight: bold; }
QPushButton { background: white; border: 1px solid #acbfc7; border-radius: 4px; padding: 6px 11px; }
QPushButton:hover { background: #e9f3f4; }
QPushButton[primary="true"] { background: #106b6d; color: white; border-color: #106b6d; }
QPushButton:disabled { color: #839098; background: #edf0f2; }
QLineEdit,QSpinBox,QComboBox,QPlainTextEdit,QListWidget,QTableWidget { background: white;
    border: 1px solid #bdcbd1; border-radius: 3px; padding: 3px; }
QStatusBar { background: #e8eef1; }
"""
