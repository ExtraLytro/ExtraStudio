"""Settings → AI features…: add or remove the AI parts in the packaged app."""
from __future__ import annotations

import os
import sys
import threading

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (QComboBox, QDialog, QFileDialog, QFormLayout, QHBoxLayout,
                               QLabel, QMessageBox, QProgressBar, QPushButton, QVBoxLayout)

from extralytro import aiparts

from .workers import run_task

SUBFOLDER = "ExtraStudio-AI"             # made inside a folder the user picks


def offered():
    """Only the packaged app adds parts itself; a source install uses setup.bat."""
    return bool(getattr(sys, "frozen", False))


def root(settings):
    return settings.value("ai/folder") or aiparts.DEFAULT_ROOT


def startup(settings):
    """Before the main window: load installed parts and finish earlier removals."""
    if not offered():
        return None
    r = root(settings)
    threading.Thread(target=aiparts.cleanup, args=(r,), daemon=True).start()
    return aiparts.activate(r)


class AiDialog(QDialog):
    changed = Signal()                   # parts were added and are ready to use

    def __init__(self, settings, parent=None, detect=aiparts.detect, install=aiparts.install,
                 manifest=None):
        super().__init__(parent)
        self.setWindowTitle("AI features")
        self.setMinimumWidth(560)
        self.settings = settings
        self._install = install
        self.manifest = manifest or aiparts.load_manifest()
        self.root = root(settings)
        self.targets = []
        self.busy = False
        self._cancel = threading.Event()

        intro = QLabel("AI upscaling and AI-sharpened depth need extra parts that depend on "
                       "your graphics card. Everything else in ExtraStudio works without them.")
        intro.setWordWrap(True)
        self.lbl_state = QLabel()
        self.lbl_state.setWordWrap(True)
        self.lbl_gpu = QLabel("Looking…")
        self.lbl_gpu.setWordWrap(True)
        self.cmb = QComboBox()
        self.cmb.currentIndexChanged.connect(self._refresh)
        self.lbl_size = QLabel()
        self.lbl_folder = QLabel()
        self.lbl_folder.setWordWrap(True)
        self.b_folder = QPushButton("Change…")
        self.b_folder.clicked.connect(self._choose_folder)
        row = QHBoxLayout()
        row.addWidget(self.lbl_folder, 1)
        row.addWidget(self.b_folder)
        form = QFormLayout()
        form.addRow("Status", self.lbl_state)
        form.addRow("Graphics card", self.lbl_gpu)
        form.addRow("AI parts for", self.cmb)
        form.addRow("Size", self.lbl_size)
        form.addRow("Folder", row)
        note = QLabel("The parts come straight from the Python Package Index (pypi.org) and "
                      "pytorch.org, under their makers' own licences; the NVIDIA and DirectML "
                      "parts include closed-source libraries from NVIDIA and Microsoft. Each "
                      "file is checked before use. The AI models (14 to 95 MB each) download "
                      "the first time you use a feature.")
        note.setWordWrap(True)
        note.setStyleSheet("color:#888")
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.setVisible(False)
        self.lbl_msg = QLabel()
        self.lbl_msg.setWordWrap(True)
        self.b_get = QPushButton("Download and install")
        self.b_get.clicked.connect(self.start)
        self.b_cancel = QPushButton("Cancel download")
        self.b_cancel.clicked.connect(self.cancel)
        self.b_remove = QPushButton("Remove…")
        self.b_remove.clicked.connect(self._ask_remove)
        self.b_close = QPushButton("Close")
        self.b_close.clicked.connect(self.close)
        buttons = QHBoxLayout()
        for b in (self.b_get, self.b_cancel, self.b_remove):
            buttons.addWidget(b)
        buttons.addStretch(1)
        buttons.addWidget(self.b_close)
        v = QVBoxLayout(self)
        for w in (intro, form, note, self.bar, self.lbl_msg, buttons):
            v.addWidget(w) if hasattr(w, "setVisible") else v.addLayout(w)
        self._refresh()
        run_task(lambda progress=None: detect(), on_done=self._detected,
                 on_error=lambda m: self._detected(None))

    # -- state -----------------------------------------------------------
    def _detected(self, hw):
        self.targets = aiparts.available_targets(hw) if hw else []
        names = list(hw["gpus"]) if hw else []
        if hw and hw["nvidia"] and not any("nvidia" in n.lower() for n in names):
            names.insert(0, "NVIDIA card")
        if hw and hw["system"] == "darwin" and self.targets:
            names = ["Apple silicon"]
        self.lbl_gpu.setText(", ".join(names) or "None that AI can use; it will run on the "
                                                 "processor")
        self.cmb.blockSignals(True)
        self.cmb.clear()
        for i, t in enumerate(self.targets):
            self.cmb.addItem(aiparts.LABELS[aiparts.backend(t)]
                             + ("  (recommended)" if i == 0 else ""), t)
        self.cmb.blockSignals(False)
        if not self.targets:
            self.lbl_gpu.setText("AI parts aren't available for this computer")
        self._refresh()

    def _packages(self):
        t = self.cmb.currentData()
        return aiparts.packages(self.manifest, t) if t else None

    def _refresh(self, *_):
        have, pkgs = aiparts.installed(self.root), self._packages()
        if have:
            text = f"Installed: {aiparts.LABELS[aiparts.backend(have['target'])]}"
            if have.get("device"):
                text += f", running on {have['device']}"
            if aiparts.needs_restart(have):
                text += ". Restart ExtraStudio to use them"
            elif have["lock"] != aiparts.lock_id(self.manifest["targets"].get(
                    have["target"], [])):
                text += ". A newer set is available"
            self.lbl_state.setText(text + ".")
        else:
            self.lbl_state.setText("Not installed.")
        if pkgs:
            left = aiparts.remaining_download(self.root, pkgs)
            size = aiparts.download_size(pkgs)
            self.lbl_size.setText(
                f"{aiparts.human(size)} download"
                + (f" ({aiparts.human(left)} left)" if left < size else "")
                + f", {aiparts.human(aiparts.unpacked_size(pkgs))} on disk afterwards")
        else:
            self.lbl_size.setText("")
        self.lbl_folder.setText(os.path.normpath(self.root))
        same = bool(have and pkgs and have["lock"] == aiparts.lock_id(pkgs))
        self.b_get.setEnabled(bool(pkgs) and not self.busy and not same)
        self.cmb.setEnabled(not self.busy and len(self.targets) > 1)
        self.b_folder.setEnabled(not self.busy and not have)
        self.b_remove.setEnabled(not self.busy and (bool(have) or os.path.isdir(
            os.path.join(self.root, "downloads"))))
        self.b_cancel.setVisible(self.busy)
        self.bar.setVisible(self.busy)

    # -- actions ---------------------------------------------------------
    def _choose_folder(self):
        d = QFileDialog.getExistingDirectory(self, "Folder for the AI parts", self.root)
        if d:
            aiparts.remove(self.root)    # only partial downloads: nothing is installed here
            self.root = os.path.join(d, SUBFOLDER)
            self.settings.setValue("ai/folder", self.root)
            self._refresh()

    def start(self):
        target = self.cmb.currentData()
        if self.busy or not target:
            return
        self._cancel.clear()
        self.busy = True
        self.bar.setValue(0)
        self.lbl_msg.setText("Starting…")
        self._refresh()
        folder, cancelled, install, manifest = (self.root, self._cancel.is_set, self._install,
                                                self.manifest)

        def work(progress=None):
            try:
                info = install(folder, target, progress=lambda f, t: progress((f, t)),
                               cancelled=cancelled, manifest=manifest)
            except aiparts.Cancelled:
                return "cancelled", None
            except aiparts.PartsError as e:
                aiparts.log.error("AI parts: %s", e)
                return "error", str(e)
            if not aiparts.needs_restart(info):
                aiparts.activate(folder)
                import torch  # noqa: F401  (slow the first time: not on the UI thread)
                import transformers  # noqa: F401
            return "ok", info

        run_task(work, on_done=self._finished, on_progress=self._progress,
                 on_error=lambda m: self._finished(("error", m)))

    def _progress(self, p):
        self.bar.setValue(int(p[0] * 1000))
        self.lbl_msg.setText(p[1])

    def _finished(self, result):
        kind, value = result
        self.busy = False
        self.b_get.setText("Download and install")
        if kind == "ok":
            gpu_target = aiparts.backend(value["target"]) != "cpu"
            msg = "The AI parts are installed"
            msg += (". Restart ExtraStudio to use them." if aiparts.needs_restart(value)
                    else " and ready to use.")
            if gpu_target and not value.get("gpu"):
                msg += (" They can't use your graphics card, though, so AI will run on the "
                        "processor, which is slow. A newer graphics driver may help"
                        + (", or choose DirectML above." if "win-directml" in self.targets
                           and value["target"].startswith("win-cuda") else "."))
            self.lbl_msg.setText(msg)
        elif kind == "cancelled":
            self.lbl_msg.setText("Cancelled. What has already arrived is kept, so you can "
                                 "continue later.")
            self.b_get.setText("Continue")
        else:
            self.lbl_msg.setText(value)
            self.b_get.setText("Try again")
        self._refresh()
        if kind == "ok" and not aiparts.needs_restart(value):
            self.changed.emit()

    def cancel(self):
        self._cancel.set()
        if self.busy:
            self.lbl_msg.setText("Cancelling…")

    def _ask_remove(self):
        if QMessageBox.question(self, "Remove AI parts", "Remove the AI parts and any partial "
                                "downloads? You can download them again later. Your photos and "
                                "finished upscales stay.") == QMessageBox.Yes:
            self.remove()

    def remove(self):
        gone = aiparts.remove(self.root)
        self.b_get.setText("Download and install")
        self.lbl_msg.setText("Removed." if gone else
                             "Removed. ExtraStudio is still using some of the files; they are "
                             "deleted the next time it starts.")
        self._refresh()
