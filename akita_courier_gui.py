# SPDX-License-Identifier: GPL-3.0-or-later
"""Native desktop interface for the Akita Courier CLI worker."""

import json
import os
import sys
import time
from pathlib import Path

from PySide6.QtCore import QProcess, QSettings, QSize, Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QFont, QIcon, QKeySequence, QPalette, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QFileDialog,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QProgressBar,
    QStackedWidget,
    QWidget,
)

from akita_courier_config import (
    ADDRESS_LENGTH,
    APP_NAME,
    DEFAULT_DIRECTORY,
    ORGANIZATION,
    PRODUCT_NAME,
    check_source,
    default_identity_path,
    load_identity,
    normalize_address,
    service_hash,
)
from akita_courier_widgets import (
    ACCENT,
    ASSETS,
    CENTER,
    GREEN,
    MUTED,
    ElidedLabel,
    Field,
    FilePicker,
    Station,
    button,
    glyph,
    human_size,
    icon,
    icon_button,
    label,
    layout,
    mono,
    panel,
    rule,
    set_style,
)

SCRIPT = Path(__file__).resolve().with_name("akita_courier.py")
ADDRESS_HINT = f"Use the {ADDRESS_LENGTH}-character hash from the receiver."
POLICIES = {
    "prompt": ("Ask before replacing", "Unanswered requests are skipped after 25 seconds."),
    "skip": ("Skip existing files", "Existing files stay unchanged."),
    "overwrite": ("Replace existing files", "Incoming files will replace existing copies without asking."),
}


def configure_app(app):
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(PRODUCT_NAME)
    app.setOrganizationName(ORGANIZATION)
    app.setWindowIcon(QIcon(str(ASSETS / "akita.svg")))
    app.setStyle("Fusion")
    font = QFont()
    font.setFamilies(["Inter", "Segoe UI", "Adwaita Sans", "Helvetica Neue", "Noto Sans"])
    app.setFont(font)
    palette = app.palette()
    for role, color in (
        (QPalette.Window, "#101217"),
        (QPalette.WindowText, "#f4f5fa"),
        (QPalette.Base, "#12151b"),
        (QPalette.Text, "#f4f5fa"),
        (QPalette.Button, "#252934"),
        (QPalette.ButtonText, "#f4f5fa"),
        (QPalette.PlaceholderText, "#8e97a9"),
        (QPalette.Highlight, ACCENT),
        (QPalette.HighlightedText, "#15171d"),
    ):
        palette.setColor(role, QColor(color))
    app.setPalette(palette)
    theme = (ASSETS / "theme.qss").read_text(encoding="utf-8")
    app.setStyleSheet(theme.replace("__ASSETS__", ASSETS.as_posix()))


def app_settings():
    """Carry over saved paths once, leaving the old preferences untouched."""
    settings = QSettings()
    if not settings.contains("importedPaths"):
        previous = QSettings(ORGANIZATION, "Akita Zmodem")
        for key in ("identity", "folder", "config"):
            if not settings.contains(key) and previous.contains(key):
                settings.setValue(key, previous.value(key))
        settings.setValue("importedPaths", True)
    return settings


def dialog(parent, title):
    window = QDialog(parent)
    window.setWindowTitle(title)
    window.setMinimumWidth(464)
    box = layout(window, 14, 24)
    box.addWidget(label(title, "heading"))
    return window, box


def path_display(path):
    """Keep long filenames readable, selectable and horizontally scrollable."""
    field = QLineEdit(path)
    field.setReadOnly(True)
    field.setAccessibleName("File path")
    field.setCursorPosition(len(path))
    return field


def choose_folder(parent, edit):
    folder = QFileDialog.getExistingDirectory(parent, "Choose folder", os.path.expanduser(edit.text()))
    if folder:
        edit.setText(folder)


def show_folder(parent, folder):
    path = Path(folder).expanduser().absolute()
    if not path.is_dir() or not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
        window, box = dialog(parent, "Could not open folder")
        box.addWidget(path_display(str(path)))
        box.addWidget(button("Close", window.accept))
        window.exec()


class Activity(QWidget):
    """A bounded, in-memory list. No filenames or peer addresses are logged to settings."""

    def __init__(self):
        super().__init__()
        box = layout(self, 0, (10, 10, 10, 12))
        header = layout(None, 9, (11, 2, 2, 9), True)
        header.addWidget(glyph("activity", 20, ACCENT))
        title = label("Transfer activity", "title")
        title.setMinimumHeight(32)
        header.addWidget(title)
        header.addStretch()
        self.clear_button = button("Clear", self.clear, style="small")
        header.addWidget(self.clear_button)
        box.addLayout(header)
        box.addWidget(rule())
        self.pages = QStackedWidget()
        box.addWidget(self.pages, 1)
        empty = QWidget()
        center = layout(empty, 7)
        center.addStretch()
        center.addWidget(glyph("history", 36, "#798298"), 0, CENTER)
        center.addSpacing(3)
        center.addWidget(label("No transfers yet", "label"), 0, CENTER)
        center.addWidget(label("Sent and received files will appear here.", "hint"), 0, CENTER)
        center.addStretch()
        self.pages.addWidget(empty)
        self.items = QListWidget()
        self.items.setAccessibleName("Transfer activity")
        self.items.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.items.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.items.setCursor(Qt.CursorShape.PointingHandCursor)
        self.items.itemClicked.connect(self.details)
        self.items.itemActivated.connect(self.details)
        self.pages.addWidget(self.items)
        self.clear()

    def clear(self):
        self.items.clear()
        self.pages.setCurrentIndex(0)
        self.clear_button.hide()

    def record(self, sending, path, size, outcome, message):
        timestamp = time.strftime("%H:%M")
        title, color = {
            "success": ("Sent" if sending else "Received", GREEN),
            "skipped": ("Skipped", ACCENT),
            "failed": ("Failed", "#ff9b8b"),
            "cancelled": ("Cancelled", MUTED),
        }[outcome]
        name = os.path.basename(path) if path else "Incoming transfer"
        item = QListWidgetItem()
        item.setSizeHint(QSize(0, 64))
        item.setData(Qt.ItemDataRole.UserRole, (path, title, message))
        item.setData(Qt.ItemDataRole.AccessibleTextRole, f"{name}, {title}, {timestamp}")
        self.items.insertItem(0, item)
        row = QWidget()
        content = layout(row, 10, (10, 5, 10, 5), True)
        content.addWidget(glyph("out" if sending else "in", 18, ACCENT if sending else GREEN))
        text = layout(None, 2)
        text.addWidget(ElidedLabel(name, "label"))
        text.addWidget(label(f"{human_size(size)}  ·  {timestamp}", "hint"))
        content.addLayout(text, 1)
        status = label(title)
        status.setStyleSheet(f"color:{color}; font-size:13px; font-weight:600;")
        content.addWidget(status)
        self.items.setItemWidget(item, row)
        if self.items.count() > 100:
            self.items.takeItem(100)
        self.pages.setCurrentIndex(1)
        self.items.scrollToTop()
        self.clear_button.show()

    def details(self, item):
        path, title, message = item.data(Qt.ItemDataRole.UserRole)
        window, box = dialog(self, title)
        if path:
            box.addWidget(path_display(path))
        if message:
            box.addWidget(label(message, "secondary", True))
        actions = layout(None, 8, horizontal=True)
        if path:
            actions.addWidget(
                button("Open folder", lambda: show_folder(window, os.path.dirname(path)), "folder")
            )
        actions.addStretch()
        actions.addWidget(button("Close", window.accept))
        box.addLayout(actions)
        window.exec()


class Window(QWidget):
    def __init__(self, args, settings=None):
        super().__init__()
        self.setObjectName("window")
        self.setWindowTitle(PRODUCT_NAME)
        self.settings = settings if settings is not None else app_settings()
        self.identity = args.identity or self.settings.value("identity", default_identity_path())
        self.config = args.config or self.settings.value("config", "")
        self.folder = (
            args.recvdir
            if args.recvdir != DEFAULT_DIRECTORY
            else self.settings.value("folder", DEFAULT_DIRECTORY)
        )
        self.path = ""
        self.address = ""
        self.process = None
        self.stopping = self.closing = False
        self.verbose = getattr(args, "verbose", 0)
        self.conflict = None
        self.active_path = ""
        self.size_bytes = 0
        self.setAcceptDrops(True)
        root = layout(self, 0, (28, 0, 28, 28))
        header = layout(None, 12, (2, 21, 0, 21), True)
        header.addWidget(glyph("akita", 41))
        header.addWidget(label(PRODUCT_NAME, "brand"))
        header.addStretch()
        header.addWidget(button("Help", self.help, "help", "quiet"))
        self.settings_button = button("Settings", self.preferences, "settings")
        header.addWidget(self.settings_button)
        root.addLayout(header)

        body = layout(None, 20, horizontal=True)
        root.addLayout(body, 1)
        left = panel()
        body.addWidget(left, 57)
        controls = layout(left, 0)
        tabs = layout(None, 0, (24, 5, 24, 0), True)
        self.send_tab = button("Send", lambda: self.select_mode(True), "send", "tab")
        self.receive_tab = button("Receive", lambda: self.select_mode(False), "receive", "tab")
        for tab in (self.send_tab, self.receive_tab):
            tab.setCheckable(True)
            tab.setIconSize(QSize(20, 20))
            tabs.addWidget(tab, 1)
        controls.addLayout(tabs)
        controls.addWidget(rule())
        content = layout(None, 0, 26)
        controls.addLayout(content, 1)
        self.pages = QStackedWidget()
        self.pages.addWidget(self.send_page())
        self.pages.addWidget(self.receive_page(args.conflict_policy))
        self.pages.addWidget(self.progress_page())
        content.addWidget(self.pages, 1)
        self.notice = label("", "error", True)
        self.notice.hide()
        content.addWidget(self.notice)
        content.addSpacing(21)
        self.action = button("Send file", self.act, "send", "primary")
        self.action.setIconSize(QSize(20, 20))
        content.addWidget(self.action)

        right = layout(None, 20)
        body.addLayout(right, 43)
        right.addWidget(self.station_panel())
        activity_panel = panel()
        self.activity = Activity()
        layout(activity_panel).addWidget(self.activity)
        right.addWidget(activity_panel, 1)
        self.select_mode(True)
        self.content = content
        self.header = header
        self.setMinimumSize(800, 572)
        area = self.screen().availableGeometry()
        self.resize(min(1024, area.width()), min(684, area.height() - 40))
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setFocus()
        self.load_address()
        if args.file:
            self.select_file(os.path.abspath(os.path.expanduser(args.file)))
        if args.destination:
            self.destination.edit.setText(args.destination)
        QShortcut(QKeySequence.StandardKey.Open, self, self.browse)
        QShortcut(QKeySequence("Ctrl+Return"), self, self.act)
        QShortcut(QKeySequence("F1"), self, self.help)

    def station_panel(self):
        card = panel()
        box = layout(card, 0)
        self.station = Station()
        box.addWidget(self.station)
        address_box = layout(None, 3, (21, 15, 16, 15))
        address_box.addWidget(label("Your receive address", "secondary"))
        row = layout(None, 6, horizontal=True)
        self.address_text = label()
        mono(self.address_text)
        self.address_text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        row.addWidget(self.address_text, 1)
        self.copy_button = icon_button("copy", "Copy receive address", self.copy_address)
        self.copy_timeout = QTimer(self, singleShot=True, interval=1600)
        self.copy_timeout.timeout.connect(lambda: self.copy_button.setIcon(icon("copy")))
        row.addWidget(self.copy_button)
        address_box.addLayout(row)
        box.addLayout(address_box)
        return card

    def send_page(self):
        page = QWidget()
        box = layout(page)
        self.picker = FilePicker(self.browse, self.clear_file)
        box.addWidget(self.picker, 1)
        box.addSpacing(23)
        box.addWidget(label("Receiver address", "label"))
        box.addSpacing(9)
        self.destination = Field("hash", "Enter receiver address", "Paste", "paste", self.paste)
        self.destination.edit.returnPressed.connect(self.act)
        self.destination.edit.textChanged.connect(self.destination_changed)
        box.addWidget(self.destination)
        box.addSpacing(8)
        self.address_hint = label(ADDRESS_HINT, "hint", True)
        box.addWidget(self.address_hint)
        return page

    def receive_page(self, policy):
        page = QWidget()
        box = layout(page, 0)
        self.receive_title = label("Receive files", "heading")
        box.addWidget(self.receive_title)
        box.addSpacing(10)
        self.receive_help = label("", "secondary", True)
        box.addWidget(self.receive_help)
        box.addStretch()
        folder_row = layout(None, 5, horizontal=True)
        folder_row.addWidget(label("Save files to", "label"))
        folder_row.addStretch()
        self.open_folder = icon_button(
            "external", "Open receive folder", lambda: show_folder(self, self.directory.edit.text())
        )
        folder_row.addWidget(self.open_folder)
        box.addLayout(folder_row)
        box.addSpacing(6)
        self.directory = Field(
            "folder", "Receive folder", "Browse", "folder", lambda: choose_folder(self, self.directory.edit)
        )
        self.directory.edit.setText(os.path.expanduser(self.folder))
        self.directory.edit.textChanged.connect(self.folder_changed)
        self.folder_changed()
        box.addWidget(self.directory)
        box.addStretch()
        box.addSpacing(18)
        box.addWidget(label("If a file already exists", "label"))
        box.addSpacing(9)
        self.policy = QComboBox()
        self.policy.setAccessibleName("If a file already exists")
        self.policy_hint = label("", "hint", True)
        self.policy.currentIndexChanged.connect(self.policy_changed)
        for key, (title, _) in POLICIES.items():
            self.policy.addItem(title, key)
        self.policy.setCurrentIndex(self.policy.findData(policy))
        box.addWidget(self.policy)
        box.addSpacing(9)
        box.addWidget(self.policy_hint)
        box.addStretch()
        return page

    def progress_page(self):
        page = QWidget()
        box = layout(page, 12)
        box.addStretch()
        box.addWidget(glyph("file", 54, ACCENT), 0, CENTER)
        self.filename = ElidedLabel(style="heading")
        self.filename.setAlignment(CENTER)
        box.addWidget(self.filename)
        self.phase = label("", "secondary", True)
        self.phase.setAlignment(CENTER)
        box.addWidget(self.phase)
        box.addSpacing(20)
        self.progress = QProgressBar()
        self.progress.setAccessibleName("Transfer progress")
        self.progress.setFixedHeight(10)
        self.progress.setTextVisible(False)
        box.addWidget(self.progress)
        numbers = layout(None, 6, horizontal=True)
        self.bytes_label = label("", "secondary")
        self.percent = label("", "accent")
        numbers.addWidget(self.bytes_label)
        numbers.addStretch()
        numbers.addWidget(self.percent)
        box.addLayout(numbers)
        box.addStretch()
        return page

    def load_address(self):
        try:
            self.address = service_hash(load_identity(self.identity)).hex()
        except (OSError, ValueError) as exc:
            self.address = ""
            self.message(f"{exc} Check your identity in Settings.")
        self.address_text.setText(self.address or "Identity unavailable")
        self.copy_button.setEnabled(bool(self.address))

    def copy_address(self):
        QApplication.clipboard().setText(self.address)
        self.copy_button.setIcon(icon("check", GREEN))
        self.copy_timeout.start()

    def paste(self):
        text = QApplication.clipboard().text().strip()
        self.destination.edit.setText(text)
        self.destination.edit.setFocus()
        self.validate_address()

    def destination_changed(self):
        self.notice.hide()
        self.destination.mark("invalid", False)
        self.address_hint.setText(ADDRESS_HINT)
        set_style(self.address_hint, "hint")

    def validate_address(self):
        try:
            address = normalize_address(self.destination.edit.text())
            if address == self.address:
                raise ValueError("Use the address of the other device.")
            self.destination.edit.setText(address)
            return address
        except ValueError as exc:
            self.destination.mark("invalid", True)
            self.address_hint.setText(str(exc))
            set_style(self.address_hint, "error")
            self.destination.edit.setFocus()
            return None

    def folder_changed(self):
        self.open_folder.setEnabled(os.path.isdir(os.path.expanduser(self.directory.edit.text())))

    def policy_changed(self):
        self.policy_hint.setText(POLICIES[self.policy.currentData()][1])

    def select_mode(self, sending):
        if self.process:
            return
        self.sending = sending
        self.send_tab.setChecked(sending)
        self.receive_tab.setChecked(not sending)
        self.send_tab.setIcon(icon("send", ACCENT if sending else MUTED))
        self.receive_tab.setIcon(icon("receive", MUTED if sending else ACCENT))
        self.pages.setCurrentIndex(0 if sending else 1)
        self.notice.hide()
        self.idle()

    def idle(self):
        self.station.status("Idle")
        self.receive_title.setText("Receive files")
        self.receive_help.setText(
            "Start listening and share your receive address. Partial files resume automatically."
        )
        self.action.setText("Send file" if self.sending else "Start listening")
        self.action.setIcon(icon("send" if self.sending else "radio", "#26170f"))
        set_style(self.action, "primary")
        for widget in (
            self.action,
            self.settings_button,
            self.directory,
            self.policy,
            self.send_tab,
            self.receive_tab,
        ):
            widget.setEnabled(True)

    def message(self, text, style="error"):
        self.notice.setText(text)
        self.notice.setContentsMargins(0, 5 if text else 0, 0, 0)
        set_style(self.notice, style)
        self.notice.setVisible(bool(text))

    def browse(self):
        if self.process or not self.sending:
            return
        path, _ = QFileDialog.getOpenFileName(self, "Select a file to send", self.path)
        if path:
            self.select_file(path)

    def select_file(self, path):
        try:
            info = check_source(path)
        except (OSError, ValueError) as exc:
            self.message(str(exc))
            return False
        self.path = path
        self.size_bytes = info.st_size
        self.picker.show_file(os.path.basename(path), info.st_size)
        self.notice.hide()
        return True

    def clear_file(self):
        self.path = ""
        self.picker.show_file()
        self.notice.hide()

    def resizeEvent(self, event):
        compact = self.height() < 660
        y = 12 if compact else 21
        padding = 16 if compact else 26
        self.header.setContentsMargins(2, y, 0, y)
        self.content.setContentsMargins(24 if compact else 26, padding, 24 if compact else 26, padding)
        margin = max(20 if compact else 28, (self.width() - 1320) // 2)
        self.layout().setContentsMargins(margin, 0, margin, 16 if compact else 28)
        super().resizeEvent(event)

    def dragEnterEvent(self, event):
        if not self.process and self.sending and event.mimeData().hasUrls():
            event.acceptProposedAction()
            self.picker.highlight = True
            self.picker.update()

    def dragLeaveEvent(self, event):
        self.picker.highlight = False
        self.picker.update()

    def dropEvent(self, event):
        self.dragLeaveEvent(event)
        urls = event.mimeData().urls()
        if len(urls) == 1 and urls[0].isLocalFile():
            if self.select_file(urls[0].toLocalFile()):
                event.acceptProposedAction()
        else:
            self.message("Drop one local file at a time.")

    def act(self):
        if self.process:
            self.stop()
            return
        self.notice.hide()
        if not self.address:
            self.load_address()
            if not self.address:
                return
        args = ["-u", str(SCRIPT), "--gui-worker", "--identity", self.identity]
        if self.config:
            args += ["--config", self.config]
        if self.verbose:
            args += ["-" + "v" * self.verbose]
        if self.sending:
            if not self.path:
                self.browse()
                if not self.path:
                    return
            address = self.validate_address()
            if not address or not self.select_file(self.path):
                return
            args += ["send", "-d", address, "-f", self.path]
            self.active_path = self.path
            self.show_progress(self.path, self.size_bytes, "Starting Reticulum…")
        else:
            folder = os.path.expanduser(self.directory.edit.text().strip())
            if not folder or (os.path.exists(folder) and not os.path.isdir(folder)):
                self.message("Choose a folder for received files.")
                self.directory.edit.setFocus()
                return
            self.folder = os.path.abspath(folder)
            self.directory.edit.setText(self.folder)
            args += ["receive", "--recvdir", self.folder, "--conflict-policy", self.policy.currentData()]
            self.receive_title.setText("Starting Reticulum…")

        for widget in (self.send_tab, self.receive_tab, self.settings_button, self.directory, self.policy):
            widget.setEnabled(False)
        self.station.status("Starting", ACCENT)
        self.action.setText("Cancel transfer" if self.sending else "Stop listening")
        self.action.setIcon(icon("stop", "#ffad9c"))
        set_style(self.action, "stop")
        self.stopping = False
        self.worker_error = ""
        self.process = QProcess(self)
        if self.verbose:
            self.process.setProcessChannelMode(QProcess.ProcessChannelMode.ForwardedErrorChannel)
        else:
            self.process.setStandardErrorFile(QProcess.nullDevice())
        self.process.readyReadStandardOutput.connect(self.read_events)
        self.process.finished.connect(self.finished)
        self.process.errorOccurred.connect(self.process_error)
        self.process.start(sys.executable, args)

    def stop(self):
        if self.stopping or not self.process:
            return
        self.stopping = True
        self.action.setEnabled(False)
        self.action.setText("Stopping…")
        self.station.status("Stopping", ACCENT)
        self.process.write(b"stop\n")
        # Allow the worker to save progress and release the RNS interface.
        worker = self.process
        QTimer.singleShot(4000, lambda: worker.kill() if self.process is worker else None)

    def process_error(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self.worker_error = self.process.errorString()
            self.finished(1)

    def read_events(self):
        while self.process.canReadLine():
            try:
                event = json.loads(bytes(self.process.readLine()))
            except (ValueError, UnicodeError):
                continue
            self.handle_event(event)

    def show_progress(self, path, size, phase):
        self.notice.hide()
        self.pages.setCurrentIndex(2)
        self.filename.setText(os.path.basename(path))
        self.size_bytes = size
        self.phase.setText(phase)
        self.progress.setRange(0, 0)
        self.progress.reset()
        self.percent.clear()
        self.bytes_label.setText(human_size(size))

    def listening(self):
        self.pages.setCurrentIndex(1)
        self.station.status("Listening", GREEN)
        self.receive_title.setText("Listening for files")
        self.receive_help.setText("Keep this window open to accept incoming files.")
        self.action.setText("Stop listening")
        self.folder_changed()

    def handle_event(self, event):
        kind = event["event"]
        if self.stopping and kind != "result":
            return
        if kind == "error":
            self.worker_error = event["message"]
        elif kind == "listening":
            self.address = event["address"]
            self.address_text.setText(self.address)
            self.settings.setValue("folder", self.folder)
            self.listening()
        elif kind == "status":
            self.phase.setText(event["message"])
            self.station.status("Sending" if self.percent.text() else "Connecting", ACCENT)
        elif kind == "offer":
            self.active_path = os.path.join(self.folder, event["name"])
            self.show_progress(self.active_path, event["size"], "Incoming file…")
            self.station.status("Receiving", GREEN)
        elif kind == "conflict":
            self.ask_replace(event["name"], event["request_id"])
        elif kind == "start":
            self.start_offset = event["offset"]
            self.size_bytes = event["size"]
            self.started = time.monotonic()
            self.progress.setRange(0, 1000)
            direction = "Sending" if self.sending else "Receiving"
            self.station.status(direction, ACCENT if self.sending else GREEN)
            self.phase.setText(
                f"Resuming at {human_size(self.start_offset)}…" if self.start_offset else f"{direction} file…"
            )
            self.update_progress(self.start_offset)
        elif kind == "progress":
            self.update_progress(event["offset"])
        elif kind == "result":
            self.finish_transfer(event["outcome"], event["message"])
            if not self.sending and not self.stopping:
                self.listening()

    def update_progress(self, offset):
        fraction = offset / self.size_bytes if self.size_bytes else 1
        self.progress.setValue(int(fraction * 1000))
        self.percent.setText(f"{int(fraction * 100)}%")
        text = f"{human_size(offset)} of {human_size(self.size_bytes)}"
        elapsed = time.monotonic() - self.started
        if elapsed > 0.3 and offset > self.start_offset:
            text += f"  ·  {human_size((offset - self.start_offset) / elapsed)}/s"
        self.bytes_label.setText(text)

    def finish_transfer(self, outcome, message):
        if self.conflict:
            self.conflict.reject()
        if self.stopping and outcome != "success":
            outcome, message = "cancelled", "Transfer cancelled."
        elif outcome == "skipped":
            message = "The receiver kept the existing file."
        size = self.size_bytes if self.active_path else 0
        self.activity.record(self.sending, self.active_path, size, outcome, message)
        self.active_path = ""
        if self.sending and outcome == "success":
            self.clear_file()
        self.message(message, "error" if outcome == "failed" else "hint")
        if self.sending and not self.stopping:
            self.action.setEnabled(False)
            self.action.setText("Finishing…")

    def finished(self, code, status=None):
        self.read_events()
        self.process.deleteLater()
        self.process = None
        if self.active_path:
            self.finish_transfer("failed", self.worker_error or "The transfer stopped unexpectedly.")
        elif self.worker_error:
            self.message(self.worker_error)
        elif not self.stopping and not self.sending:
            self.message("The receiver stopped unexpectedly. Check your Reticulum configuration.")
        self.pages.setCurrentIndex(0 if self.sending else 1)
        self.idle()
        self.stopping = False
        if self.closing:
            self.close()

    def ask_replace(self, name, request_id):
        window, box = dialog(self, "Replace existing file?")
        box.addWidget(path_display(name))
        box.addWidget(
            label(
                "This file already exists and cannot be resumed. "
                "It will be skipped if you don’t decide within 25 seconds.",
                "secondary",
                True,
            )
        )
        actions = layout(None, 10, horizontal=True)
        actions.addStretch()
        skip = button("Skip", window.reject)
        actions.addWidget(skip)
        actions.addWidget(button("Replace file", window.accept))
        box.addLayout(actions)
        self.conflict = window
        window.finished.connect(lambda result: self.answer_conflict(result, request_id))
        window.open()
        skip.setFocus()

    def answer_conflict(self, result, request_id):
        if self.process and not self.stopping:
            decision = "overwrite" if result else "skip"
            self.process.write(f"{decision} {request_id}\n".encode("ascii"))
        self.conflict.deleteLater()
        self.conflict = None

    def preferences(self):
        window, box = dialog(self, "Settings")
        window.setMinimumWidth(536)
        box.addWidget(label("Reticulum identity", "label"))

        def browse_identity():
            file, _ = QFileDialog.getOpenFileName(window, "Select identity", key.edit.text())
            if file:
                key.edit.setText(file)

        key = Field("file", "Identity file", "Browse", "folder", browse_identity)
        key.edit.setText(os.path.expanduser(self.identity))
        box.addWidget(key)
        box.addWidget(
            label(
                "Your identity determines your receive address. A new path creates a new key. "
                "Keep this file private.",
                "secondary",
                True,
            )
        )
        box.addSpacing(4)
        box.addWidget(label("Reticulum configuration folder", "label"))
        config = Field(
            "folder",
            "Use Reticulum’s default folder",
            "Browse",
            "folder",
            lambda: choose_folder(window, config.edit),
        )
        config.edit.setText(self.config)
        box.addWidget(config)
        warning = label("", "error", True)
        warning.hide()
        box.addWidget(warning)

        def save():
            path = os.path.abspath(os.path.expanduser(key.edit.text().strip() or default_identity_path()))
            directory = os.path.expanduser(config.edit.text().strip())
            try:
                if directory and not os.path.isfile(os.path.join(directory, "config")):
                    raise ValueError("Choose a Reticulum folder containing a config file.")
                load_identity(path)
            except (ValueError, OSError) as exc:
                warning.setText(str(exc))
                warning.show()
                return
            self.identity = path
            self.config = os.path.abspath(directory) if directory else ""
            self.settings.setValue("identity", self.identity)
            self.settings.setValue("config", self.config)
            self.notice.hide()
            self.load_address()
            window.accept()

        actions = layout(None, 8, horizontal=True)
        actions.addStretch()
        cancel = button("Cancel", window.reject)
        cancel.setMinimumHeight(50)
        actions.addWidget(cancel)
        actions.addWidget(button("Save settings", save, style="primary"))
        box.addLayout(actions)
        window.exec()

    def help(self):
        window, box = dialog(self, "Transfer a file")
        for title, text in (
            (
                "1. Connect both devices",
                (
                    "Both devices need a Reticulum path to each other. "
                    "You can choose your identity and network configuration in Settings."
                ),
            ),
            (
                "2. Start the receiver",
                (
                    "On the receiving device, choose Receive, select a folder and "
                    "start listening. Copy the receive address and share it with the sender."
                ),
            ),
            (
                "3. Send one file",
                (
                    "Drop a file smaller than 4 GiB, paste the receiver address and select "
                    "Send file. To resume an interruption, send the same unchanged file to the same folder."
                ),
            ),
        ):
            box.addWidget(label(title, "label"))
            box.addWidget(label(text, "secondary", True))
        actions = layout(None, 8, horizontal=True)
        actions.addWidget(button("About Akita Courier", lambda: self.about(window), style="quiet"))
        actions.addStretch()
        actions.addWidget(button("Close", window.accept))
        box.addLayout(actions)
        window.exec()

    def about(self, parent):
        window, box = dialog(parent, PRODUCT_NAME)
        window.resize(610, 490)
        box.addWidget(label(ORGANIZATION + "  ·  GPL-3.0-or-later", "secondary"))
        license_text = QPlainTextEdit()
        license_text.setReadOnly(True)
        license_text.setAccessibleName("Copyright and license")
        try:
            contents = [(SCRIPT.parent / file).read_text(encoding="utf-8") for file in ("NOTICE", "LICENSE")]
            license_text.setPlainText("\n".join(contents))
        except OSError as error:
            license_text.setPlainText(str(error))
        box.addWidget(license_text, 1)
        box.addWidget(button("Close", window.accept))
        window.exec()

    def closeEvent(self, event):
        if self.process:
            self.closing = True
            self.stop()
            event.ignore()
        else:
            event.accept()


def run_gui(args):
    if sys.platform.startswith("linux") and not any(
        os.getenv(key) for key in ("DISPLAY", "WAYLAND_DISPLAY", "QT_QPA_PLATFORM")
    ):
        print("No desktop display available. Run with --help for command-line options.", file=sys.stderr)
        return 1
    app = QApplication([sys.argv[0]])
    configure_app(app)
    window = Window(args)
    window.show()
    return app.exec()
