# Copyright (C) 2027 Makis
# SPDX-License-Identifier: GPL-3.0-or-later
"""Settings → External AI…: set up the AI that big prints can be enlarged with."""
from __future__ import annotations

import time
from dataclasses import replace

import numpy as np
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QHBoxLayout,
                               QLabel, QLineEdit, QMessageBox, QPushButton,
                               QStackedWidget, QVBoxLayout, QWidget)

from . import cloudai, keystore, ownai
from .workers import run_task

KINDS = [("Off", ownai.OFF), ("A program on this computer", ownai.PROGRAM),
         ("Stable Diffusion web UI or Forge, here or on my network", ownai.SERVER),
         ("ComfyUI, here or on my network", ownai.COMFY),
         ("A cloud service: fal.ai (sends photos online)", ownai.CLOUD)]

PAGES = {ownai.OFF: 0, ownai.PROGRAM: 1, ownai.SERVER: 2, ownai.COMFY: 2, ownai.CLOUD: 3}

SERVER_NOTE = {
    ownai.SERVER: "Start Stable Diffusion web UI (AUTOMATIC1111) or Forge with the --api option.",
    ownai.COMFY: "Uses the models in ComfyUI's models/upscale_models folder. Pick a 4x one if you can.",
}

WARNING = "color:#e09030; font-weight:bold"


def sample():
    """A small colourful picture for the test button."""
    y, x = np.mgrid[0:96, 0:128].astype(np.float32)
    return np.stack([x / 127, y / 95, 0.5 + 0.4 * np.sin(x / 5)], -1)


def _note(text):
    w = QLabel(text)
    w.setWordWrap(True)
    w.setStyleSheet("color:#888")
    return w


class OwnAiDialog(QDialog):
    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self.setWindowTitle("External AI")
        self.setMinimumWidth(560)
        self.resize(600, 420)
        self.settings = settings
        self._server = None              # the kind of server the fields are about
        c = ownai.OwnAi.load(settings)

        intro = QLabel("Big prints (about 4000×4000) can be enlarged by an AI upscaler you already have, "
                       "such as one on a faster computer on your network, or by an online service, instead "
                       "of the built-in AI. "
                       "It works without the built-in AI parts, and may invent detail.\n\n"
                       "Once it is set up, choose it on the Export tab: size Big print, Enlarge with External.")
        intro.setWordWrap(True)
        self.kind = QComboBox()
        for label, k in KINDS:
            self.kind.addItem(label, k)
        self.kind.setCurrentIndex(max(0, self.kind.findData(c.kind)))

        prog = QWidget()
        f = QFormLayout(prog)
        self.program = QLineEdit(c.program)
        self.program.setPlaceholderText("For example realesrgan-ncnn-vulkan")
        b = QPushButton("Browse…")
        b.clicked.connect(self._browse)
        row = QHBoxLayout()
        row.addWidget(self.program, 1)
        row.addWidget(b)
        self.args = QLineEdit(c.args)
        f.addRow("Program", row)
        f.addRow("Options", self.args)
        f.addRow(_note("{input} and {output} stand for the picture files; keep both. The options "
                       "filled in are for Real-ESRGAN (realesrgan-ncnn-vulkan). To use another "
                       "model, change the name after -n. The program runs with your user's "
                       "rights, so only choose one you trust."))

        serv = QWidget()
        f = QFormLayout(serv)
        self.url = QLineEdit(c.url)
        self.upscaler = QComboBox()
        self.upscaler.setEditable(True)
        self.upscaler.setEditText(c.upscaler)
        self.b_find = QPushButton("Find upscalers")
        self.b_find.clicked.connect(self.find)
        row = QHBoxLayout()
        row.addWidget(self.upscaler, 1)
        row.addWidget(self.b_find)
        f.addRow("Address", self.url)
        f.addRow("Upscaler", row)
        self.serv_note = _note("")
        f.addRow(self.serv_note)
        f.addRow(_note("Addresses on the internet are refused here, so your photos stay on your own "
                       "network."))

        cloud = QWidget()
        f = QFormLayout(cloud)
        warn = QLabel("⚠ Every photo you enlarge this way is sent over the internet to fal.ai and processed "
                      "by an online AI model. ExtraStudio asks fal.ai not to keep the photo and to delete "
                      "the result after an hour, but can't check that it does. fal.ai charges your account, "
                      "by the second.")
        warn.setWordWrap(True)
        warn.setStyleSheet(WARNING)
        self.key = QLineEdit(c.key)
        self.key.setEchoMode(QLineEdit.Password)
        link = QLabel(f'<a href="{cloudai.KEYS_PAGE}">Get a key</a> (needs a fal.ai account)')
        link.setOpenExternalLinks(True)
        self.cloud_model = QComboBox()
        self.cloud_model.addItems(cloudai.CHOICES)
        self.cloud_model.setCurrentIndex(max(0, self.cloud_model.findText(c.cloud_model)))
        self.agree = QCheckBox("I understand that these photos are sent online")
        self.agree.setChecked(c.online_ok == 1)
        f.addRow(warn)
        f.addRow("Your key", self.key)
        f.addRow("", link)
        f.addRow("Model", self.cloud_model)
        f.addRow(self.agree)
        f.addRow(_note(("The key is stored encrypted for your Windows account. " if keystore.LASTS else
                        "The key is forgotten when ExtraStudio closes. ")
                       + "Test sends a small pattern, not a photo."))

        self.pages = QStackedWidget()
        for w in (_note("Choose where your AI runs."), prog, serv, cloud):
            self.pages.addWidget(w)
        self.kind.currentIndexChanged.connect(self._show_kind)

        self.msg = QLabel()
        self.msg.setWordWrap(True)
        self.b_test = QPushButton("Test")
        self.b_test.clicked.connect(self.test)
        b_save, b_cancel = QPushButton("Save"), QPushButton("Cancel")
        b_save.setDefault(True)
        b_save.clicked.connect(self.accept)
        b_cancel.clicked.connect(self.reject)
        buttons = QHBoxLayout()
        buttons.addWidget(self.b_test)
        buttons.addStretch(1)
        buttons.addWidget(b_save)
        buttons.addWidget(b_cancel)

        form = QFormLayout()
        form.addRow("The external AI is", self.kind)
        v = QVBoxLayout(self)
        v.addWidget(intro)
        v.addLayout(form)
        v.addWidget(self.pages)
        v.addWidget(self.msg)
        v.addLayout(buttons)
        v.addWidget(_note("External AI was contributed by zmakis."))
        self._show_kind()

    def config(self):
        return ownai.OwnAi(self.kind.currentData(), self.program.text().strip(),
                           self.args.text().strip(), self.url.text().strip(),
                           self.upscaler.currentText().strip(), self.cloud_model.currentText(),
                           int(self.agree.isChecked()), self.key.text().strip())

    def _show_kind(self, *_):
        k = self.kind.currentData()
        self.pages.setCurrentIndex(PAGES[k])
        if k in SERVER_NOTE:
            self.serv_note.setText(SERVER_NOTE[k])
            usual = {ownai.SERVER: ownai.DEFAULT_URL, ownai.COMFY: ownai.COMFY_URL}
            if self.url.text().strip() in usual.values():
                self.url.setText(usual[k])
            if self._server not in (None, k):                             # the other's models
                self.upscaler.clear()
                self.upscaler.clearEditText()
            self._server = k
        self.b_test.setEnabled(self.kind.currentData() != ownai.OFF)
        self.msg.clear()

    def _browse(self):
        p, _ = QFileDialog.getOpenFileName(self, "Your AI program", self.program.text())
        if p:
            self.program.setText(p)

    def _run(self, fn, button, done):
        button.setEnabled(False)

        def finish(show, value):
            button.setEnabled(True)
            show(value)

        run_task(fn, on_done=lambda r: finish(done, r),
                 on_error=lambda m: finish(self.msg.setText, m.removeprefix("OwnAiError: ")),
                 on_progress=lambda p: self.msg.setText(str(p)))

    def find(self):
        c = self.config()
        self.msg.setText("Asking the server…")
        self._run(lambda progress=None: ownai.server_upscalers(c), self.b_find, self._found)

    def _found(self, names):
        now = self.upscaler.currentText()
        self.upscaler.clear()
        self.upscaler.addItems(names)
        if now:
            self.upscaler.setEditText(now)
        self.msg.setText(f"The server has {len(names)} upscalers. Choose one from the list." if names else
                         "The server has no upscale models yet. Add one to it first.")

    def test(self):
        c = replace(self.config(), online_ok=1)          # only the pattern below is sent
        if not c.ready():
            self.msg.setText({ownai.PROGRAM: "Choose a program first.",
                              ownai.CLOUD: "Fill in your key first."}.get(
                                  c.kind, "Fill in the address and choose an upscaler first."))
            return
        self.msg.setText("Testing with a small picture…")

        def work(progress=None):
            img, t = sample(), time.monotonic()
            out = ownai.run(img, c, progress)
            said = (f"It works: {img.shape[1]}×{img.shape[0]} became {out.width}×{out.height} "
                    f"in {time.monotonic() - t:.0f} s. A photo takes longer.")
            if out.width < img.shape[1] * ownai.SCALE:
                said += (f" Big prints need {ownai.SCALE}x, so the rest is enlarged without AI. "
                         f"A {ownai.SCALE}x model would be sharper.")
            return said

        self._run(work, self.b_test, self.msg.setText)

    def accept(self):
        c = self.config()
        try:
            if c.kind == ownai.PROGRAM:
                ownai.command(c, "in", "out")
            elif c.kind in (ownai.SERVER, ownai.COMFY):
                c.url = ownai.local_url(c.url)
                if not c.upscaler:
                    raise ownai.OwnAiError("Choose an upscaler first.")
            elif c.kind == ownai.CLOUD:
                if not c.key:
                    raise ownai.OwnAiError("Fill in your key first.")
                if not c.online_ok:
                    raise ownai.OwnAiError("Tick the box to confirm that these photos are sent online.")
        except ownai.OwnAiError as e:
            QMessageBox.warning(self, "External AI", str(e))
            return
        c.save(self.settings)
        super().accept()
