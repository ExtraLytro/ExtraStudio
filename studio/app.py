"""ExtraStudio — main window."""
from __future__ import annotations
import os
import sys

from PySide6.QtCore import QSettings, Qt, QUrl
from PySide6.QtGui import QAction, QDesktopServices, QPalette, QColor, QFont, QIcon
from PySide6.QtWidgets import (QApplication, QMainWindow, QTabWidget, QWidget, QVBoxLayout,
                               QHBoxLayout, QLineEdit, QPushButton, QPlainTextEdit, QLabel,
                               QMessageBox)

from extralytro import safety

from . import applog
from .library import Library
from .library_tab import LibraryTab
from .camera_tab import CameraTab
from .editor import Editor
from . import ai_dialog

APP_NAME = "ExtraStudio"
BRAND_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "brand")
AMBER = QColor(0xE9, 0xA2, 0x3B)        # brand accent (assets/brand/BRAND.md)
VERSION = "0.4.0-alpha.1"


def licences_file():
    """The licence notices: in the packaged app they cover everything bundled with it
    (packaging/notices.py); from source there's only ExtraStudio's own licence."""
    root = getattr(sys, "_MEIPASS", None)
    if root:
        return os.path.join(root, "licenses", "THIRD_PARTY_NOTICES.txt")
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "LICENSE")


class ConsoleTab(QWidget):
    """Advanced: read-only monitor commands (safety.check_console is the allowlist)."""

    def __init__(self, camera_tab, parent=None):
        super().__init__(parent)
        self.camera_tab = camera_tab
        warn = QLabel("Advanced. Asks the camera's own command shell for information. Only "
                      "commands that read are allowed: " + safety.CONSOLE_HELP)
        warn.setWordWrap(True)
        warn.setStyleSheet("color:#c9a227")
        self.out = QPlainTextEdit()
        self.out.setReadOnly(True)
        self.out.setFont(QFont("Consolas", 10))
        self.inp = QLineEdit()
        self.inp.setPlaceholderText("e.g.  ver   ·   dir I:\\   ·   rfibat")
        self.inp.returnPressed.connect(self.run)
        b = QPushButton("Run")
        b.clicked.connect(self.run)
        h = QHBoxLayout()
        h.addWidget(self.inp, 1)
        h.addWidget(b)
        v = QVBoxLayout(self)
        v.addWidget(warn)
        v.addWidget(self.out, 1)
        v.addLayout(h)

    def run(self):
        cmd = self.inp.text().strip()
        if not cmd:
            return
        if self.camera_tab.session.cam is None:
            self.out.appendPlainText("Not connected — connect on the Camera tab first.")
            return
        self.out.appendPlainText("> " + cmd)
        self.inp.clear()
        try:
            cmd = safety.check_console(cmd)
        except safety.BlockedCommand as e:
            self.out.appendPlainText(f"! {e}")
            return

        def job(cam, progress=None):
            return cam.shell(cmd)

        self.camera_tab.run_on_camera(job, on_done=lambda r: self.out.appendPlainText(r.rstrip()),
                                      on_error=lambda m: self.out.appendPlainText("! " + m))


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.resize(1360, 860)
        self.settings = QSettings("ExtraLytro", "Studio")
        self.library = Library(self.settings.value("library/root") or None)

        self.tabs = QTabWidget()
        self.library_tab = LibraryTab(self.library, self.settings)
        self.camera_tab = CameraTab(self.library, self.settings)
        self.editor = Editor(self.settings)
        self.console = ConsoleTab(self.camera_tab)
        self.tabs.addTab(self.library_tab, "Library")
        self.tabs.addTab(self.editor, "Edit")
        self.tabs.addTab(self.camera_tab, "Camera")
        self.tabs.addTab(self.console, "Console")
        self.setCentralWidget(self.tabs)

        self.library_tab.openItem.connect(self.open_item)
        self.library_tab.status.connect(self.show_status)
        self.editor.status.connect(self.show_status)
        self.editor.thumbChanged.connect(self.library_tab.thumb_ready)
        self.camera_tab.libraryChanged.connect(self.library_tab.refresh)

        sm = self.menuBar().addMenu("&Settings")
        self.ai_dialog = None
        if ai_dialog.offered():
            a = QAction("AI features…", self)
            a.triggered.connect(self.show_ai_dialog)
            sm.addAction(a)
        self.editor.aiSetupWanted.connect(self.show_ai_dialog)
        self.dev_menu = sm.addMenu("AI processing device")
        self.ai_device_label = QLabel()
        self.statusBar().addPermanentWidget(self.ai_device_label)
        self._build_device_menu()
        self.act_auto = QAction("AI-upscale photos automatically when opened", self,
                                checkable=True)
        self.act_auto.setToolTip("On by default when a GPU is available. Results are "
                                 "cached, so each photo is only processed once.")
        self.act_auto.setChecked(self.editor._auto_enhance_wanted())
        self.act_auto.toggled.connect(lambda on: self.settings.setValue("ai/auto_enhance", on))
        sm.addAction(self.act_auto)

        a = QAction("Make sharper library previews in the background", self, checkable=True)
        a.setToolTip("Shows each photo as it opens in the editor, in full detail. Takes up to "
                     "a minute per photo, once, and only while the library is open.")
        a.setChecked(self.library_tab.previews_wanted())
        a.toggled.connect(self.library_tab.set_previews)
        sm.addAction(a)

        m = self.menuBar().addMenu("&Help")
        a = QAction("Open log folder", self)
        a.triggered.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(applog.LOG_DIR)))
        m.addAction(a)
        a = QAction("Licences", self)
        a.triggered.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(licences_file())))
        m.addAction(a)
        a = QAction("About", self)
        a.triggered.connect(self.about)
        m.addAction(a)
        self.show_status(f"Library: {self.library.root}")

    def _build_device_menu(self):
        from PySide6.QtGui import QActionGroup
        try:
            from extralytro.device import available_devices
            devs = available_devices()
        except Exception:            # noqa: BLE001
            devs = [("auto", "Automatic"), ("cpu", "CPU")]
        self.dev_menu.clear()
        cur = self.settings.value("ai/device", "auto")
        grp = QActionGroup(self)
        for key, label in devs:
            a = QAction(label, self, checkable=True)
            a.setChecked(key == cur)
            a.triggered.connect(lambda _=False, k=key: self._set_device(k))
            grp.addAction(a)
            self.dev_menu.addAction(a)
        self._set_device(cur, announce=False)

    def show_ai_dialog(self):
        if self.ai_dialog is None:
            self.ai_dialog = ai_dialog.AiDialog(self.settings, self)
            self.ai_dialog.changed.connect(self._ai_added)
        self.ai_dialog.show()
        self.ai_dialog.raise_()
        self.ai_dialog.activateWindow()

    def _ai_added(self):
        """The packaged app has just added the AI parts: use them without a restart."""
        self._build_device_menu()
        self.editor.refresh_ai()
        self.act_auto.blockSignals(True)     # show the new default without storing it
        self.act_auto.setChecked(self.editor._auto_enhance_wanted())
        self.act_auto.blockSignals(False)

    def _set_device(self, key, announce=True):
        self.settings.setValue("ai/device", key)
        try:
            from extralytro.device import describe, get_device
            d = describe(get_device(key))
        except Exception as e:       # noqa: BLE001
            if "torch" not in str(e):
                d = f"unavailable: {e}"
            elif ai_dialog.offered():
                d = "not installed (Settings → AI features)"
            else:
                d = "CPU (AI features need torch)"
        self.ai_device_label.setText(f"AI: {d}")
        if announce:
            self.show_status(f"AI processing will use {d}")

    def show_status(self, msg):
        self.statusBar().showMessage(str(msg), 15000)

    def open_item(self, item):
        self.tabs.setCurrentWidget(self.editor)
        self.editor.open_item(item)

    def about(self):
        QMessageBox.about(self, APP_NAME, f"<b>{APP_NAME}</b> {VERSION}<br>"
                          "Manage and develop photos from first-generation Lytro "
                          "light-field cameras: import over Wi-Fi or USB, refocus, change "
                          "viewpoint, extract depth, upscale and export.<br><br>"
                          "Copyright © 2026 the ExtraLytro contributors. Free software under "
                          "the GNU GPL, version 3 or later, with no warranty. "
                          "See Help → Licences.")

    def closeEvent(self, e):
        if self.ai_dialog:
            self.ai_dialog.cancel()          # a download stops and continues another time
        self.editor._save()
        self.editor._thumb_from_screen()
        self.library_tab._on_screen = False   # a preview being made stops
        self.camera_tab.shutdown()
        super().closeEvent(e)


def _dark(app):
    app.setStyle("Fusion")
    p = QPalette()
    base, text = QColor(32, 33, 36), QColor(225, 225, 225)
    for role, c in ((QPalette.Window, base), (QPalette.WindowText, text),
                    (QPalette.Base, QColor(24, 25, 27)), (QPalette.AlternateBase, base),
                    (QPalette.Text, text), (QPalette.Button, QColor(45, 46, 50)),
                    (QPalette.ButtonText, text), (QPalette.Highlight, AMBER),
                    (QPalette.HighlightedText, Qt.black), (QPalette.ToolTipBase, base),
                    (QPalette.ToolTipText, text)):
        p.setColor(role, c)
    p.setColor(QPalette.Disabled, QPalette.Text, QColor(110, 110, 110))
    p.setColor(QPalette.Disabled, QPalette.ButtonText, QColor(110, 110, 110))
    app.setPalette(p)


def app_icon():
    """The ExtraStudio icon at every size Qt may ask for."""
    icon = QIcon()
    for size in (16, 24, 32, 48, 64, 128, 256, 512):
        path = os.path.join(BRAND_DIR, "png", f"icon-{size}.png")
        if os.path.exists(path):
            icon.addFile(path)
    return icon


def _set_windows_app_id():
    """Give the taskbar our own icon and grouping instead of python.exe's."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("ExtraLytro.ExtraStudio")
    except (AttributeError, OSError):
        pass


def main():
    applog.setup(VERSION)
    from PIL import ImageFile
    ImageFile.LOAD_TRUNCATED_IMAGES = True      # some camera JPGs end early
    _set_windows_app_id()
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setWindowIcon(app_icon())
    _dark(app)
    ai_dialog.startup(QSettings("ExtraLytro", "Studio"))
    w = MainWindow()
    w.show()
    if os.environ.get("EXTRASTUDIO_SMOKE"):     # packaged-build check: start, then quit
        from PySide6.QtCore import QTimer
        QTimer.singleShot(500, app.quit)
    return app.exec()
