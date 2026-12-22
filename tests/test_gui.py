"""Offscreen desktop tests, including real QProcess workers on loopback."""

import json
import os
import time
from types import SimpleNamespace

import pytest

pytest.importorskip("PySide6")
from PySide6.QtCore import QMimeData, QPoint, QPointF, QSettings, Qt, QUrl, qVersion
from PySide6.QtGui import QDragEnterEvent, QDropEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog
from test_loopback import make_configs

from akita_courier_gui import Window, configure_app


def wait_until(condition, timeout=6):
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "Timed out waiting for the desktop app"
        QTest.qWait(15)


@pytest.fixture(scope="module")
def app():
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("QT_QPA_PLATFORM", "offscreen")
        app = QApplication.instance() or QApplication([])
        configure_app(app)
        yield app


@pytest.fixture
def windows(app, tmp_path):
    opened = []

    def create(role):
        args = SimpleNamespace(
            identity=str(tmp_path / role / "test.key"),
            config=str(tmp_path / role),
            recvdir=str(tmp_path / "inbox"),
            conflict_policy="prompt",
            file=None,
            destination=None,
        )
        settings = QSettings(str(tmp_path / f"{role}.ini"), QSettings.Format.IniFormat)
        window = Window(args, settings)
        opened.append(window)
        window.show()
        app.processEvents()
        return window

    yield create
    for window in opened:
        window.close()
    wait_until(lambda: all(w.process is None for w in opened))
    for window in opened:
        window.deleteLater()
    app.processEvents()


def click(button):
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    QApplication.processEvents()


def drop(window, *paths):
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(path)) for path in paths])
    point = QPointF if tuple(map(int, qVersion().split(".")[:2])) >= (6, 12) else QPoint
    args = (
        point(150, 200),
        Qt.DropAction.CopyAction,
        mime,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    QApplication.sendEvent(window, QDragEnterEvent(*args))
    event = QDropEvent(*args)
    QApplication.sendEvent(window, event)
    return event.isAccepted()


def test_picker_and_validation(windows, tmp_path, monkeypatch):
    source = tmp_path / ("test" * 30 + ".bin")
    source.write_bytes(b"hello")
    window = windows("sender")
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (str(source), ""))
    click(window.picker)
    assert window.path == str(source)
    click(window.picker.remove)
    assert not window.path
    assert not drop(window, source, source)
    assert not drop(window, tmp_path)
    assert drop(window, source)
    assert window.path == str(source)
    window.destination.edit.setText("wrong")
    click(window.action)
    assert window.process is None
    assert window.address_hint.objectName() == "error"
    click(window.copy_button)
    click(window.destination.action)
    assert window.destination.edit.text() == window.address
    assert window.validate_address() is None
    QApplication.clipboard().setText(" <" + "ABCDEF01" * 4 + "> ")
    click(window.destination.action)
    assert window.validate_address() == "abcdef01" * 4
    window.resize(800, 572)
    QApplication.processEvents()
    assert window.destination.y() > window.picker.geometry().bottom() + 20
    assert window.station.art.isValid()


def test_listener_validation_and_sender_cancel(windows, tmp_path):
    make_configs(tmp_path)
    source = tmp_path / "data"
    source.write_bytes(b"test")
    window = windows("sender")
    click(window.receive_tab)
    window.directory.edit.setText(str(source))
    click(window.action)
    assert window.notice.isVisible()
    assert window.process is None
    click(window.send_tab)
    window.select_file(str(source))
    window.destination.edit.setText("00" * 16)
    click(window.action)
    assert not window.receive_tab.isEnabled()
    click(window.action)
    wait_until(lambda: window.process is None)
    assert window.receive_tab.isEnabled()
    assert window.path == str(source)
    assert window.activity.items.item(0).data(Qt.UserRole)[1] == "Cancelled"


def test_live_gui_resume_and_replace(windows, tmp_path):
    make_configs(tmp_path)
    receiver, sender = windows("receiver"), windows("sender")
    click(receiver.receive_tab)
    click(receiver.action)
    wait_until(lambda: receiver.receive_title.text() == "Listening for files", timeout=12)
    click(receiver.copy_button)
    click(sender.destination.action)
    assert sender.destination.edit.text() == receiver.address

    source = tmp_path / "example.bin"
    data = bytes(range(256)) * 20
    source.write_bytes(data)
    inbox = tmp_path / "inbox"
    target = inbox / source.name
    target.write_bytes(data[:900])
    checkpoint = inbox / (source.name + ".checkpoint")
    info = source.stat()
    checkpoint.write_text(
        json.dumps(
            {
                "filename": source.name,
                "offset": 900,
                "size": len(data),
                "mtime": int(info.st_mtime),
                "mode": info.st_mode & 0o777,
            }
        )
    )
    sender.select_file(str(source))
    click(sender.action)
    wait_until(lambda: sender.process is None and receiver.activity.items.count() == 1, timeout=45)
    assert sender.activity.items.item(0).data(Qt.UserRole)[1] == "Sent", sender.notice.text()
    assert sender.start_offset == receiver.start_offset == 900
    assert target.read_bytes() == data
    assert not checkpoint.exists()
    assert not sender.path
    source.write_bytes(b"replacement")
    sender.select_file(str(source))
    click(sender.action)
    wait_until(lambda: receiver.conflict is not None, timeout=45)
    assert target.read_bytes() == data
    receiver.conflict.accept()
    wait_until(lambda: sender.process is None and receiver.activity.items.count() == 2)
    assert target.read_bytes() == source.read_bytes()
    assert sorted(os.listdir(inbox)) == [source.name]
    click(receiver.action)
    wait_until(lambda: receiver.process is None)
    click(receiver.activity.clear_button)
    assert receiver.activity.items.count() == 0


def test_brand_and_previous_settings(app, monkeypatch, tmp_path):
    import akita_courier_gui as gui

    assert app.applicationDisplayName() == "Akita Courier for Reticulum"
    assert app.applicationName() == "Akita Courier"
    assert gui.SCRIPT.name == "akita_courier.py" and gui.SCRIPT.is_file()

    current = QSettings(str(tmp_path / "current.ini"), QSettings.Format.IniFormat)
    previous = QSettings(str(tmp_path / "previous.ini"), QSettings.Format.IniFormat)
    for key in ("identity", "folder", "config"):
        previous.setValue(key, f"previous/{key}")
    current.setValue("config", "new/config")
    monkeypatch.setattr(gui, "QSettings", lambda *args: previous if args else current)
    assert gui.app_settings().value("identity") == "previous/identity"
    assert current.value("folder") == "previous/folder"
    assert current.value("config") == "new/config"
    current.remove("folder")
    assert not gui.app_settings().contains("folder")
    assert previous.value("folder") == "previous/folder"
