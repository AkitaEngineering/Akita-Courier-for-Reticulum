# SPDX-License-Identifier: GPL-3.0-or-later
"""Small, reusable Qt controls and scalable artwork for Akita Courier."""

from html import escape
from pathlib import Path

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QAbstractButton,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

ASSETS = Path(__file__).resolve().parent / "assets"
ACCENT = "#ffa363"
MUTED = "#afb5c4"
GREEN = "#6ddcb1"
CENTER = Qt.AlignmentFlag.AlignCenter

# All glyphs use the same stroke and a 24-unit grid.
PATHS = {
    "send": "M21 3 14 21 10 14 3 10ZM10 14 21 3",
    "receive": "M12 3V14M7 9L12 14 17 9M4 14V19Q4 21 6 21H18Q20 21 20 19V14",
    "copy": "M10 9H19Q21 9 21 11V19Q21 21 19 21H10Q8 21 8 19V11Q8 9 10 9ZM15 5V4Q15 3 13 3H5Q3 3 3 5V13Q3 15 5 15",
    "paste": "M9 5H6Q4 5 4 7V19Q4 21 6 21H18Q20 21 20 19V7Q20 5 18 5H15M9 3H15V7H9ZM9 12H15M9 16H13",
    "activity": "M2 12H7L10 4 14 20 17 12H22",
    "settings": "M10 2H14L15 5 17 6 20 5 22 9 20 11V13L22 15 20 19 17 18 15 19 14 22H10L9 19 7 18 4 19 2 15 4 13V11L2 9 4 5 7 6 9 5ZM15.5 12a3.5 3.5 0 1 1-7 0 3.5 3.5 0 1 1 7 0",
    "help": "M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0M9 9a3 3 0 1 1 4 2.8Q12 12.4 12 14M12 17v.2",
    "folder": "M2 7Q2 5 4 5H9L12 8H20Q22 8 22 10V18Q22 20 20 20H4Q2 20 2 18ZM2 10H22",
    "file": "M6 2H14L20 8V20Q20 22 18 22H6Q4 22 4 20V4Q4 2 6 2ZM14 2V8H20M8 13H16M8 17H14",
    "hash": "M10 3 6 21M18 3 14 21M4 9H21M3 15H20",
    "close": "M6 6 18 18M6 18 18 6",
    "check": "M4 12 10 18 20 6",
    "stop": "M7 5H17Q19 5 19 7V17Q19 19 17 19H7Q5 19 5 17V7Q5 5 7 5Z",
    "radio": "M14 12a2 2 0 1 1-4 0 2 2 0 1 1 4 0M7 7Q2 12 7 17M17 7Q22 12 17 17M4 4Q-3 12 4 20M20 4Q27 12 20 20",
    "history": "M3 11a9 9 0 1 1 2 7M3 5V11H9M12 7V12L15.5 14",
    "out": "M6 18 18 6M7 6H18V17",
    "in": "M18 6 6 18M17 18H6V7",
    "external": "M10 5H5Q3 5 3 7V19Q3 21 5 21H17Q19 21 19 19V14M12 12 21 3M14 3H21V10",
}


def icon(name, color=MUTED):
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
        f'<path fill="none" stroke="{color}" stroke-width="1.85" stroke-linejoin="round" '
        f'stroke-linecap="round" d="{PATHS[name]}"/></svg>'
    )
    image = QPixmap(72, 72)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    QSvgRenderer(svg.encode()).render(painter)
    painter.end()
    return QIcon(image)


def set_style(widget, name):
    widget.setObjectName(name)
    widget.style().unpolish(widget)
    widget.style().polish(widget)


def label(text="", style="", wrap=False):
    widget = QLabel()
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setText(text)
    widget.setWordWrap(wrap)
    widget.setObjectName(style)
    return widget


def glyph(name, size=20, color=MUTED):
    widget = label()
    picture = icon(name, color) if name in PATHS else QIcon(str(ASSETS / f"{name}.svg"))
    widget.setPixmap(picture.pixmap(QSize(size, size), widget.devicePixelRatioF()))
    return widget


class Button(QPushButton):
    def initStyleOption(self, option):
        super().initStyleOption(option)
        if option.text and not option.icon.isNull():
            option.text = "\u2002" + option.text


def button(text, callback, name="", style="", color=MUTED):
    widget = Button(text)
    widget.setObjectName(style)
    widget.setCursor(Qt.CursorShape.PointingHandCursor)
    widget.setIconSize(QSize(18, 18))
    if name:
        widget.setIcon(icon(name, color))
    widget.clicked.connect(callback)
    widget.setAutoDefault(False)
    return widget


def icon_button(name, title, callback):
    widget = button("", callback, name, "icon")
    widget.setToolTip(title)
    widget.setAccessibleName(title)
    widget.setFixedSize(34, 34)
    return widget


def layout(parent=None, spacing=0, margins=0, horizontal=False):
    box = QHBoxLayout(parent) if horizontal else QVBoxLayout(parent)
    box.setContentsMargins(*((margins,) * 4 if isinstance(margins, int) else margins))
    box.setSpacing(spacing)
    return box


def panel():
    widget = QFrame()
    widget.setObjectName("panel")
    return widget


def rule(vertical=False):
    widget = QFrame()
    widget.setObjectName("rule")
    if vertical:
        widget.setFixedSize(1, 22)
    else:
        widget.setFixedHeight(1)
    return widget


def mono(widget):
    font = widget.font()
    font.setFamilies(["Cascadia Mono", "Menlo", "DejaVu Sans Mono", "Consolas", "monospace"])
    font.setStyleHint(QFont.StyleHint.Monospace)
    widget.setFont(font)


def human_size(size):
    for unit in ("B", "KiB", "MiB", "GiB"):
        if size < 1024 or unit == "GiB":
            return f"{size:.0f} B" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024


class ElidedLabel(QLabel):
    """Constrain untrusted/long paths without expanding the window."""

    def __init__(self, text="", style=""):
        super().__init__()
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setObjectName(style)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setText(text)

    def setText(self, text):
        self.full_text = text
        super().setText(self.fontMetrics().elidedText(text, Qt.TextElideMode.ElideMiddle, self.width()))
        self.setToolTip(f"<p>{escape(text)}</p>" if text else "")

    def resizeEvent(self, event):
        self.setText(self.full_text)
        super().resizeEvent(event)


class Field(QFrame):
    """Text entry with a leading glyph and a trailing action."""

    def __init__(self, name, placeholder, action, action_icon, callback):
        super().__init__()
        self.setObjectName("field")
        row = layout(self, 9, (13, 2, 6, 2), True)
        row.addWidget(glyph(name, 18, "#8d96aa"))
        self.edit = QLineEdit()
        self.edit.setObjectName("embedded")
        self.edit.setPlaceholderText(placeholder)
        self.edit.setAccessibleName(placeholder)
        self.edit.installEventFilter(self)
        self.action = button(action, callback, action_icon, "paste")
        self.action.setIconSize(QSize(16, 16))
        row.addWidget(self.edit, 1)
        row.addWidget(rule(True))
        row.addWidget(self.action)

    def mark(self, key, value):
        self.setProperty(key, value)
        self.style().unpolish(self)
        self.style().polish(self)
        self.update()

    def eventFilter(self, obj, event):
        if event.type() in (event.Type.FocusIn, event.Type.FocusOut):
            self.mark("focused", event.type() == event.Type.FocusIn)
        return super().eventFilter(obj, event)


class Station(QWidget):
    def __init__(self):
        super().__init__()
        self.art = QSvgRenderer(str(ASSETS / "station.svg"))
        self.setMinimumHeight(136)
        self.setMaximumHeight(254)
        policy = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)
        self.badge = QLabel(self)
        self.badge.setObjectName("status")
        self.badge.move(16, 15)
        self.status("Idle")

    def status(self, text, color=MUTED):
        self.badge.setText(f'<span style="color:{color}">●</span> &nbsp;{text}')
        self.badge.adjustSize()

    def heightForWidth(self, width):
        return round(width * 200 / 480)

    def sizeHint(self):
        return QSize(346, 168)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        clip = QPainterPath()
        clip.addRoundedRect(QRectF(0, 0, self.width(), self.height() + 16), 16, 16)
        painter.setClipPath(clip)
        self.art.render(painter, QRectF(self.rect()))
        painter.end()


class FilePicker(QAbstractButton):
    def __init__(self, callback, clear):
        super().__init__()
        self.remove = icon_button("close", "Remove file", clear)
        self.remove.setParent(self)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumHeight(180)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.highlight = False
        self.clicked.connect(callback)
        box = layout(self, 5, 12)
        box.addStretch()
        self.art = glyph("upload", 162)
        box.addWidget(self.art, 0, CENTER)
        self.title = ElidedLabel(style="heading")
        self.title.setAlignment(CENTER)
        box.addWidget(self.title)
        self.subtitle = label("", "secondary")
        box.addWidget(self.subtitle, 0, CENTER)
        box.addSpacing(6)
        self.choose = label()
        self.choose.setStyleSheet(
            "background:#2a2c36; border:1px solid #444855; border-radius:8px;"
            "padding:8px 17px; font-weight:600; color:#f5f6fa;"
        )
        box.addWidget(self.choose, 0, CENTER)
        box.addStretch()
        self.show_file()

    def show_file(self, name=None, size=0):
        self.title.setText(name or "Drop a file here")
        self.subtitle.setVisible(bool(name))
        self.subtitle.setText(human_size(size))
        self.choose.setText("Change file" if name else "Browse files")
        self.setAccessibleName(self.choose.text())
        self.remove.setVisible(bool(name))
        if name:
            self.art.setPixmap(icon("file", ACCENT).pixmap(52, 52))
            self.art.show()
        else:
            self.art.setPixmap(
                QIcon(str(ASSETS / "upload.svg")).pixmap(QSize(162, 100), self.devicePixelRatioF())
            )

    def resizeEvent(self, event):
        self.remove.move(self.width() - 46, 12)
        super().resizeEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        active = self.underMouse() or self.hasFocus() or self.highlight
        pen = QPen(QColor(ACCENT if active else "#555968"), 1.5)
        pen.setDashPattern([4, 4])
        painter.setPen(pen)
        painter.setBrush(QColor("#29232a" if active else "#1e212b"))
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 13, 13)
        painter.end()
