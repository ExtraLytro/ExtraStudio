"""Camera tab → "Camera settings…": a read-only browser of the settings DB."""
from __future__ import annotations

import json

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QCheckBox, QDialog, QFileDialog, QHBoxLayout, QHeaderView,
                               QLabel, QLineEdit, QPushButton, QTableWidget, QTableWidgetItem,
                               QVBoxLayout)

from extralytro import settingsdb as D

MASK = "••••"
COLUMNS = ("Setting", "Value", "Saved in", "Meaning", "Notes")


class SettingsDialog(QDialog):
    """Shows what `extralytro.settingsdb.read` returned. `refresh` is a callable
    that re-reads from the camera and calls `show_settings` with the result."""

    def __init__(self, refresh=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Camera settings (read-only)")
        self.resize(1100, 640)
        self._refresh = refresh
        self.settings: list[D.Setting] = []

        self.filter = QLineEdit()
        self.filter.setPlaceholderText("Filter by name, value or meaning…")
        self.filter.textChanged.connect(self._fill)
        self.chk_secrets = QCheckBox("Show secrets")
        self.chk_secrets.setToolTip("The camera's own Wi-Fi password and a joined "
                                    "network's password are hidden unless this is ticked")
        self.chk_secrets.toggled.connect(self._fill)
        self.chk_notes = QCheckBox("Only entries with notes")
        self.chk_notes.toggled.connect(self._fill)
        self.btn_refresh = QPushButton("Read again")
        self.btn_refresh.clicked.connect(self._read_again)
        self.btn_refresh.setEnabled(refresh is not None)
        self.btn_export = QPushButton("Export JSON…")
        self.btn_export.clicked.connect(self._export)
        top = QHBoxLayout()
        top.addWidget(self.filter, 1)
        for w in (self.chk_notes, self.chk_secrets, self.btn_refresh, self.btn_export):
            top.addWidget(w)

        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(COLUMNS)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.verticalHeader().setVisible(False)
        self.table.setSortingEnabled(True)
        h = self.table.horizontalHeader()
        for i in range(3):
            h.setSectionResizeMode(i, QHeaderView.ResizeToContents)
        h.setSectionResizeMode(3, QHeaderView.Stretch)
        h.setSectionResizeMode(4, QHeaderView.Stretch)

        self.status = QLabel("Reading the camera's settings…")
        self.status.setWordWrap(True)
        note = QLabel("Read-only: Studio never changes settings here. Values are the "
                      "camera's live settings (RAM); the camera saves them to "
                      "B:\\SETTINGS.TXT, USER.TXT and STATE.TXT when its screen changes mode.")
        note.setWordWrap(True)
        note.setStyleSheet("color:#888")

        v = QVBoxLayout(self)
        v.addLayout(top)
        v.addWidget(self.table, 1)
        v.addWidget(self.status)
        v.addWidget(note)

    # -- data ------------------------------------------------------------
    def show_settings(self, settings):
        self.settings = list(settings)
        flagged = sum(1 for s in self.settings if s.notes)
        self.status.setText(f"{len(self.settings)} settings"
                            + (f"; {flagged} with notes (highlighted)" if flagged else ""))
        self.btn_refresh.setEnabled(self._refresh is not None)
        self._fill()

    def show_error(self, msg):
        self.status.setText(f"Couldn't read the settings: {msg}")
        self.btn_refresh.setEnabled(self._refresh is not None)

    def _read_again(self):
        self.btn_refresh.setEnabled(False)
        self.status.setText("Reading the camera's settings…")
        self._refresh()

    def _value(self, s, v):
        return MASK if s.secret and v and not self.chk_secrets.isChecked() else v

    def _fill(self, *_):
        q = self.filter.text().strip().lower()
        rows = [s for s in self.settings
                if (not q or q in f"{s.key} {s.value} {s.meaning}".lower())
                and (not self.chk_notes.isChecked() or s.notes)]
        self.table.setSortingEnabled(False)
        self.table.setRowCount(len(rows))
        for r, s in enumerate(rows):
            cells = (s.key, self._value(s, s.value), D.name_of(s.file), s.meaning,
                     "; ".join(s.notes))
            for c, text in enumerate(cells):
                it = QTableWidgetItem(text)
                if c == 1:
                    it.setToolTip(f"type: {s.kind}")
                if s.notes:
                    it.setBackground(QColor(90, 70, 20))
                self.table.setItem(r, c, it)
        self.table.setSortingEnabled(True)

    def _export(self):
        path, _ = QFileDialog.getSaveFileName(self, "Export camera settings",
                                              "camera_settings.json", "JSON (*.json)")
        if not path:
            return
        with open(path, "w", encoding="utf-8") as f:
            json.dump(D.to_json(self.settings, show_secrets=self.chk_secrets.isChecked()),
                      f, indent=2, ensure_ascii=False)
        self.status.setText(f"Exported to {path}"
                            + ("" if self.chk_secrets.isChecked() else " (secrets hidden)"))
