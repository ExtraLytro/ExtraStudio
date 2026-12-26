"""On-camera scripts: send one of the ExtraLytro Lua tools to the camera and start it.

The tools (extralytro/lua/tools, packed and linted by extralytro.luatools) run
on the camera itself, so a time-lapse keeps going after Studio disconnects or
the PC sleeps. That's the difference from the Time-lapse box, which drives the
camera from the PC. MENU on the camera stops the intervalometer.

Upload uses the Lua console (verified, Wi-Fi and USB; a packed tool takes a few
dozen commands). The faster wire-protocol upload is mapped but not yet tried
on hardware, so it isn't used here yet.
"""
from __future__ import annotations

from PySide6.QtWidgets import (QCheckBox, QComboBox, QDoubleSpinBox, QFormLayout, QGroupBox,
                               QHBoxLayout, QLabel, QLineEdit, QPushButton, QSpinBox, QWidget)

from extralytro import capture as capmod
from extralytro import lens, luatools

TITLES = {
    "intervalometer": "Time-lapse on the camera",
    "focusbracket": "Focus bracket on the camera",
    "darkframes": "Dark frames on the camera",
    "probe": "Check the camera's script support (read-only)",
}
# Settings the app fills in itself rather than showing.
HIDDEN = {"log", "usb", "positions", "min_pos", "max_pos", "max_span", "step"}


def focus_plan(cam, table, count):
    """Positions and limits for an on-camera focus bracket: the same far→near
    spacing as Studio's own focus bracket, limited to the calibrated range."""
    zoom = lens.state(cam)[0]
    if zoom is None:
        raise RuntimeError("couldn't read the lens position")
    pos = capmod.focus_positions(table, zoom, count)
    if len(pos) < 2:
        raise RuntimeError("no focus range calibrated at this zoom")
    lo, hi = table.focus_range(zoom, lens.FOCUS_MARGIN)
    return {"positions": ",".join(str(p) for p in pos), "min_pos": lo, "max_pos": hi,
            "max_span": hi - lo}


def job_run_script(cam, name, settings, table=None, progress=None):
    say = progress or (lambda *_: None)
    settings = dict(settings)
    if name == "focusbracket":
        if table is None:
            raise RuntimeError("the lens calibration isn't loaded yet")
        settings.update(focus_plan(cam, table, int(settings.pop("count", 5))))
    settings["log"] = f"i:/lua/{name}.log"
    say(f"Sending {TITLES.get(name, name)} to the camera…")
    out = luatools.deploy(cam, name, settings, run=True, native=False,
                          progress=lambda done, total: say(f"Sending… {done * 100 // max(total, 1)}%"))
    if "already running" in out:
        raise RuntimeError("another script is still running on the camera")
    return out


def job_script_log(cam, name, progress=None):
    return luatools.read_log(cam, name)


class OnCameraBox(QGroupBox):
    """The panel. `submit(fn, *a, on_done=, on_error=, on_progress=)` runs a job on
    the camera thread; `say(text)` writes to the tab's log; `lens_table()` returns
    the loaded lens.LensTable or None."""

    def __init__(self, submit, say, lens_table, parent=None):
        super().__init__("On-camera scripts (experimental)", parent)
        self._submit, self._say, self._lens_table = submit, say, lens_table
        self.setToolTip(
            "Experimental: not yet tried on a real camera. "
            "Saves a small program to the camera's I:\\LUA folder and starts it there. It keeps running "
            "after you disconnect. Press MENU on the camera to stop a time-lapse.")
        form = QFormLayout(self)
        self.tool = QComboBox()
        for name in luatools.list_tools():
            self.tool.addItem(TITLES.get(name, name), name)
        form.addRow("Script:", self.tool)
        self.fields_host = QWidget()
        self.fields = QFormLayout(self.fields_host)
        self.fields.setContentsMargins(0, 0, 0, 0)
        form.addRow(self.fields_host)
        row = QHBoxLayout()
        self.btn_run = QPushButton("Send and start")
        self.btn_log = QPushButton("Show its log")
        row.addWidget(self.btn_run)
        row.addWidget(self.btn_log)
        form.addRow(row)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        form.addRow(self.status)
        self.widgets = {}
        self.tool.currentIndexChanged.connect(self._build_fields)
        self.btn_run.clicked.connect(self.run)
        self.btn_log.clicked.connect(self.show_log)
        self._build_fields()

    # -- form ------------------------------------------------------------
    def _build_fields(self):
        while self.fields.rowCount():
            self.fields.removeRow(0)
        self.widgets = {}
        info = luatools.tool_info(self.tool.currentData())
        self.tool.setToolTip(info["summary"])
        for s in info["settings"]:
            if s["name"] in HIDDEN:
                continue
            w = self._widget(s)
            w.setToolTip(s["help"])
            self.widgets[s["name"]] = w
            self.fields.addRow(s["name"].replace("_", " ").capitalize() + ":", w)

    @staticmethod
    def _widget(s):
        d = s["default"]
        if s["type"] == "bool":
            w = QCheckBox()
            w.setChecked(bool(d))
        elif s["type"] == "number" and isinstance(d, int):
            w = QSpinBox()
            w.setRange(0, 100000)
            w.setValue(d)
        elif s["type"] == "number":
            w = QDoubleSpinBox()
            w.setRange(0, 100000)
            w.setDecimals(2)
            w.setValue(d)
        else:
            w = QLineEdit(str(d))
        return w

    def values(self):
        out = {}
        for k, w in self.widgets.items():
            if isinstance(w, QCheckBox):
                out[k] = w.isChecked()
            elif isinstance(w, (QSpinBox, QDoubleSpinBox)):
                out[k] = w.value()
            else:
                out[k] = w.text()
        return out

    # -- actions -----------------------------------------------------------
    def set_enabled(self, on):
        self.btn_run.setEnabled(on)
        self.btn_log.setEnabled(on)

    def run(self):
        name = self.tool.currentData()
        self.btn_run.setEnabled(False)
        self.status.setText("Sending…")

        def done(out):
            self.btn_run.setEnabled(True)
            self.status.setText(f"Started on the camera. Use “Show its log” to follow it.")
            self._say(f"{TITLES.get(name, name)}: started on the camera")

        def failed(msg):
            self.btn_run.setEnabled(True)
            self.status.setText(f"Not started: {msg}")
            self._say(f"{TITLES.get(name, name)}: {msg}")

        self._submit(job_run_script, name, self.values(), self._lens_table(),
                     on_done=done, on_error=failed, on_progress=self.status.setText)

    def show_log(self):
        name = self.tool.currentData()

        def done(text):
            last = [l for l in text.splitlines() if l.strip()][-12:]
            self.status.setText("\n".join(last) if last else "No log on the camera yet.")

        self._submit(job_script_log, name, on_done=done,
                     on_error=lambda m: self.status.setText(f"Couldn't read the log: {m}"))
