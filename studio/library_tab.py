"""Library tab: browse, import (folders, old .lfp libraries, backups), batch export."""
from __future__ import annotations
import os

from PySide6.QtCore import Qt, QSize, QTimer, Signal
from PySide6.QtGui import QIcon, QPixmap, QColor
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QPushButton, QListWidget,
                               QListWidgetItem, QLineEdit, QComboBox, QFileDialog, QMessageBox,
                               QProgressBar, QLabel, QMenu, QInputDialog)

from . import exports, engine, library as lib
from .workers import run_task

KIND_LABEL = {"raw": "Light field", "stack": "Focal stack", "image": "Image"}


class _Paused(Exception):
    """Previews wait: the user left the library."""


class LibraryTab(QWidget):
    openItem = Signal(object)
    status = Signal(str)

    def __init__(self, library, settings, parent=None):
        super().__init__(parent)
        self.library = library
        self.settings = settings

        bar = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search name / date…")
        self.search.textChanged.connect(self.refresh)
        self.kind = QComboBox()
        self.kind.addItems(["All", "Light fields", "Focal stacks", "Favourites"])
        self.kind.currentIndexChanged.connect(self.refresh)
        b_imp_files = QPushButton("Import files…")
        b_imp_files.clicked.connect(self.import_files)
        b_imp_dir = QPushButton("Import folder…")
        b_imp_dir.setToolTip("A camera backup, a folder of RAW+TXT, or an old Lytro Desktop "
                             "library (.lfp files) — searched recursively")
        b_imp_dir.clicked.connect(self.import_folder)
        b_export = QPushButton("Batch export…")
        b_export.clicked.connect(self.batch_export)
        b_root = QPushButton("Library location…")
        b_root.clicked.connect(self.change_root)
        for w in (self.search,):
            bar.addWidget(w, 1)
        for w in (self.kind, b_imp_files, b_imp_dir, b_export, b_root):
            bar.addWidget(w)

        self.grid = QListWidget()
        self.grid.setViewMode(QListWidget.IconMode)
        self.grid.setIconSize(QSize(200, 200))
        self.grid.setGridSize(QSize(220, 250))
        self.grid.setResizeMode(QListWidget.Adjust)
        self.grid.setMovement(QListWidget.Static)
        self.grid.setSelectionMode(QListWidget.ExtendedSelection)
        self.grid.itemDoubleClicked.connect(lambda it: self.openItem.emit(it.data(Qt.UserRole)))
        self.grid.setContextMenuPolicy(Qt.CustomContextMenu)
        self.grid.customContextMenuRequested.connect(self.menu)

        self.info = QLabel()
        self.info.setStyleSheet("color:#888")
        self.progress = QProgressBar()
        self.progress.setVisible(False)
        v = QVBoxLayout(self)
        v.addLayout(bar)
        v.addWidget(self.grid, 1)
        h = QHBoxLayout()
        h.addWidget(self.info, 1)
        h.addWidget(self.progress)
        v.addLayout(h)
        self._making = None             # the item whose preview is being made
        self._failed = set()
        self._next = QTimer(self)
        self._next.setSingleShot(True)
        self._next.setInterval(3000)
        self._next.timeout.connect(self._better_preview)
        self.refresh()

    def refresh(self):
        q = self.search.text().lower()
        k = self.kind.currentIndex()
        self.grid.clear()
        items = self.library.items()
        shown = 0
        ph = QPixmap(200, 200)
        ph.fill(QColor(50, 50, 50))
        for it in items:
            br = it.meta.get("bracket")
            tlm = it.meta.get("timelapse")
            fb = it.meta.get("focus_bracket")
            tags = (" bracket" if br else "") + (" time-lapse timelapse" if tlm else "") \
                + (" focus bracket" if fb else "")
            if q and q not in (it.name + it.date + tags).lower():
                continue
            if k == 1 and it.kind != "raw" or k == 2 and it.kind != "stack" or \
                    k == 3 and not it.meta.get("liked"):
                continue
            icon = QIcon(it.thumb) if it.thumb else QIcon(ph)
            star = "★ " if it.meta.get("liked") else ""
            what = KIND_LABEL.get(it.kind, it.kind)
            if it.meta.get("hdr"):
                what = f"HDR light field · +{it.meta['hdr'].get('added_stops', 0):.1f} stops"
            elif it.meta.get("focus_merge"):
                lo, hi = it.meta["focus_merge"].get("slope_range", (-1.5, 1.5))
                what = f"Focus merge · refocus range {hi - lo:.1f} (one photo: 3.0)"
            elif br:
                ev = br.get("ev", 0)
                what = (f"Bracket {br.get('index', 0) + 1}/{br.get('count', '?')} · "
                        + ("0 EV" if not ev else f"{ev:+.2g} EV"))
            elif fb:
                what = (f"Focus {fb.get('index', 0) + 1}/{fb.get('count', '?')} · "
                        f"step {fb.get('focus', '?')}")
            elif tlm:
                n = tlm.get("index", 0) + 1
                what = f"Time-lapse {n}/{tlm['count']}" if tlm.get("count") \
                    else f"Time-lapse frame {n}"
            if it.meta.get("dark_frame"):
                what += " · dark frame"
            w = QListWidgetItem(icon, f"{star}{it.name}\n{it.date[:10]} · {what}")
            w.setData(Qt.UserRole, it)
            w.setToolTip(it.path + (f"\n{br.get('exposure', '')}" if br else ""))
            self.grid.addItem(w)
            shown += 1
        self.info.setText(f"{shown} of {len(items)} photos · {self.library.root}")
        self._next.start()

    # -- previews ------------------------------------------------------------
    def thumb_ready(self, item):
        """Show an item's new preview, without rebuilding the list (and losing the place)."""
        for i in range(self.grid.count()):
            w = self.grid.item(i)
            it = w.data(Qt.UserRole)
            if it.path == item.path:
                it.meta.update({k: item.meta[k] for k in ("thumb_v", "thumb_best") if k in item.meta})
                w.setIcon(QIcon(item.thumb))
                return

    def showEvent(self, e):
        super().showEvent(e)
        self._next.start()

    def set_previews(self, on):
        self.settings.setValue("library/best_previews", bool(on))
        self._next.start()

    def previews_wanted(self):
        return str(self.settings.value("library/best_previews", True)).lower() in ("true", "1")

    def _better_preview(self):
        """Replace the camera's small previews by our own full-detail ones, one at a time
        and only while the library is on the screen with nothing else going on."""
        if self._making or not self.isVisible() or not self.previews_wanted():
            return
        if self.progress.isVisible():               # an import, a merge, an export
            self._next.start()
            return
        shown = [self.grid.item(i).data(Qt.UserRole) for i in range(self.grid.count())]
        left = [it for it in shown if it.path not in self._failed and lib.wants_best(it)]
        if not left:
            return
        item = self._making = left[0]
        self.status.emit(f"Making sharper library previews: {len(left)} to go")

        def work(progress=None):
            def step(p):
                if not (self._on_screen and self.previews_wanted()):
                    raise _Paused
                progress(p)
            try:
                return lib.best_thumb(item, progress=step)
            except _Paused:
                return None

        def done(path):
            self._making = None
            if path and os.path.isdir(item.path):           # not removed meanwhile
                lib.mark_best(item)
                self.thumb_ready(item)
                if len(left) == 1:
                    self.status.emit("Library previews are up to date")
            self._next.start(200)

        def err(msg):
            self._making = None
            self._failed.add(item.path)
            self._next.start(200)

        self._on_screen = True
        run_task(work, on_done=done, on_error=err)

    def hideEvent(self, e):
        super().hideEvent(e)
        self._on_screen = False

    def selected(self):
        return [w.data(Qt.UserRole) for w in self.grid.selectedItems()]

    def menu(self, pos):
        items = self.selected()
        if not items:
            return
        m = QMenu(self)
        a_open = m.addAction("Open")
        a_like = m.addAction("Toggle favourite")
        a_rename = m.addAction("Rename…")
        a_show = m.addAction("Show in Explorer")
        a_cache = m.addAction("Clear decoded cache")
        a_hdr = m.addAction("Merge to HDR")
        a_hdr.setToolTip("Merge an exposure bracket into one HDR light field "
                         "(select any photo of the bracket)")
        a_fm = m.addAction("Merge focus bracket")
        a_fm.setToolTip("Merge a focus bracket into one light field that refocuses over "
                        "all its frames' ranges (select any photo of the bracket)")
        a_tl = m.addAction("Make time-lapse video…")
        a_tl.setToolTip("An MP4 of a time-lapse (select any frame of it) or of the "
                        "selected photos, all with one focus and a steady exposure")
        m.addSeparator()
        a_del = m.addAction("Remove from library…")
        a = m.exec(self.grid.mapToGlobal(pos))
        if a == a_open:
            self.openItem.emit(items[0])
        elif a == a_like:
            for it in items:
                it.meta["liked"] = not it.meta.get("liked")
                it.save_meta()
            self.refresh()
        elif a == a_rename:
            t, ok = QInputDialog.getText(self, "Rename", "Title:", text=items[0].name)
            if ok:
                items[0].meta["title"] = t
                items[0].save_meta()
                self.refresh()
        elif a == a_show:
            from PySide6.QtCore import QUrl
            from PySide6.QtGui import QDesktopServices
            QDesktopServices.openUrl(QUrl.fromLocalFile(items[0].path))
        elif a == a_hdr:
            self.merge_hdr(items)
        elif a == a_fm:
            self.merge_focus(items)
        elif a == a_tl:
            self.timelapse_video(items)
        elif a == a_cache:
            import shutil
            for it in items:
                shutil.rmtree(it.cache_dir, ignore_errors=True)
            self.status.emit("Cache cleared")
        elif a == a_del:
            r = QMessageBox.question(self, "Remove", f"Delete {len(items)} photo(s) and their "
                                     "original files from the library folder?\nThis cannot be undone.",
                                     QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if r == QMessageBox.Yes:
                for it in items:
                    self.library.delete(it)
                self.refresh()

    def merge_hdr(self, items):
        frames = self.library.bracket_set(items)
        if len(frames) < 2:
            QMessageBox.information(self, "Merge to HDR", "Select a photo from an exposure "
                                    "bracket (Camera tab → Exposure → Bracket), or two or "
                                    "more light fields of the same scene shot at different "
                                    "exposures.")
            return
        names = ", ".join(f.stem for f in frames)
        self.status.emit(f"Merging {len(frames)} frames to HDR: {names}")
        self.progress.setVisible(True)
        self.progress.setRange(0, 0)

        def done(item):
            self.progress.setVisible(False)
            self.progress.setRange(0, 100)
            h = item.meta.get("hdr", {})
            self.status.emit(f"HDR ready: {item.name} (frames at "
                             + ", ".join(f"{e:+.2f}" for e in h.get("ev", [])) + " EV)")
            self.refresh()

        def err(msg):
            self.progress.setVisible(False)
            self.progress.setRange(0, 100)
            QMessageBox.warning(self, "Merge to HDR", msg)

        run_task(self.library.merge_hdr, frames, on_done=done, on_error=err,
                 on_progress=lambda p: self.status.emit(str(p)))

    def merge_focus(self, items):
        frames = self.library.focus_set(items)
        if len(frames) < 2:
            QMessageBox.information(self, "Merge focus bracket", "Select a photo from a focus "
                                    "bracket (Camera tab → Lens → Take a focus bracket).")
            return
        self.status.emit(f"Merging a focus bracket of {len(frames)} frames: "
                         + ", ".join(f.stem for f in frames))
        self.progress.setVisible(True)
        self.progress.setRange(0, 0)

        def done(item):
            self.progress.setVisible(False)
            self.progress.setRange(0, 100)
            fm = item.meta.get("focus_merge", {})
            lo, hi = fm.get("slope_range", (-1.5, 1.5))
            how = fm.get("how", [])
            note = "" if "metadata" not in how else                 " (some offsets from the camera's metadata: too little detail to measure)"
            self.status.emit(f"Focus merge ready: {item.name}, refocus range {lo:+.1f} to "
                             f"{hi:+.1f}{note}")
            self.refresh()

        def err(msg):
            self.progress.setVisible(False)
            self.progress.setRange(0, 100)
            QMessageBox.warning(self, "Merge focus bracket", msg)

        run_task(self.library.merge_focus, frames, on_done=done, on_error=err,
                 on_progress=lambda p: self.status.emit(str(p)))

    def timelapse_video(self, items):
        frames = self.library.timelapse_set(items)
        if len(frames) < 2:
            QMessageBox.information(self, "Time-lapse video", "Select a frame of a time-lapse "
                                    "(Camera tab → Time-lapse), or two or more light fields.")
            return
        fps, ok = QInputDialog.getInt(self, "Time-lapse video",
                                      f"{len(frames)} frames. Frames per second:",
                                      int(self.settings.value("export/timelapse_fps", 12)), 1, 60)
        if not ok:
            return
        self.settings.setValue("export/timelapse_fps", fps)
        first = exports.frame_order(frames)[0]
        default = os.path.join(self.settings.value("export/dir", ""),
                               (first.stem or first.name) + "_timelapse.mp4")
        path, _ = QFileDialog.getSaveFileName(self, "Save time-lapse video", default,
                                              "MP4 video (*.mp4)")
        if not path:
            return
        self.settings.setValue("export/dir", os.path.dirname(path))
        self.progress.setVisible(True)

        def prog(p):
            if isinstance(p, float):
                self.progress.setValue(int(p * 100))
            else:
                self.status.emit(p)

        def done(p):
            self.progress.setVisible(False)
            self.status.emit(f"Time-lapse video saved: {p} ({len(frames)} frames at {fps} fps)")

        def err(msg):
            self.progress.setVisible(False)
            QMessageBox.warning(self, "Time-lapse video", msg)

        run_task(exports.timelapse_video, frames, path, fps, on_done=done, on_error=err,
                 on_progress=prog)

    # -- import -----------------------------------------------------------
    def _import(self, paths):
        def work(progress=None):
            res = []
            for p in paths:
                res += self.library.import_path(
                    p, progress=lambda i, n, f: (progress(i / max(n, 1)), progress(os.path.basename(f))))
            return res

        def done(res):
            self.progress.setVisible(False)
            errs = [r for r in res if isinstance(r, Exception)]
            ok = len(res) - len(errs)
            self.status.emit(f"Imported {ok} photo(s)" + (f", {len(errs)} failed" if errs else ""))
            if errs:
                QMessageBox.warning(self, "Import", "Some files failed:\n" +
                                    "\n".join(str(e) for e in errs[:10]))
            self.refresh()

        def prog(p):
            if isinstance(p, float):
                self.progress.setVisible(True)
                self.progress.setValue(int(p * 100))
            else:
                self.status.emit("Importing " + p)

        run_task(work, on_done=done, on_error=lambda m: QMessageBox.warning(self, "Import", m),
                 on_progress=prog)

    def import_files(self):
        fs, _ = QFileDialog.getOpenFileNames(self, "Import", self.settings.value("import/dir", ""),
                                             "Lytro files (*.lfp *.lfr *.RAW *.raw)")
        if fs:
            self.settings.setValue("import/dir", os.path.dirname(fs[0]))
            self._import(fs)

    def import_folder(self):
        d = QFileDialog.getExistingDirectory(self, "Import folder (searched recursively)",
                                             self.settings.value("import/dir", ""))
        if d:
            self.settings.setValue("import/dir", d)
            self._import([d])

    def change_root(self):
        d = QFileDialog.getExistingDirectory(self, "Library location", self.library.root)
        if d:
            self.settings.setValue("library/root", d)
            self.library.root = d
            os.makedirs(d, exist_ok=True)
            self.refresh()

    # -- batch export --------------------------------------------------------
    def batch_export(self):
        items = [i for i in (self.selected() or []) if i.kind == "raw"]
        if not items:
            QMessageBox.information(self, "Batch export", "Select one or more light-field photos first.")
            return
        choices = ["JPEG (saved focus & edits, light field 3x)", "JPEG + depth map",
                   "Living pictures (HTML)", "Raw .lfp files", "Full light-field packages (.zip)"]
        c, ok = QInputDialog.getItem(self, "Batch export", f"{len(items)} photos as:", choices, 0, False)
        if not ok:
            return
        d = QFileDialog.getExistingDirectory(self, "Export to", self.settings.value("export/dir", ""))
        if not d:
            return
        mode = choices.index(c)

        def work(progress=None):
            out = []
            for n, it in enumerate(items):
                progress(f"{it.name} ({n + 1}/{len(items)})")
                base = os.path.join(d, it.stem or it.name)
                if mode == 3:
                    out.append(exports.save_lfp(it, base + ".lfp"))
                    continue
                lf = engine.load(it.raw, it.txt, cache_dir=it.cache_dir)
                from .library import camera_preview
                lf.ref = camera_preview(it)
                view, edits = exports.saved_view_edits(it, lf)   # as the editor opens it
                lf.ai_depth = bool(it.edits().get("ai_depth"))
                if mode == 0:
                    out.append(exports.save_image(lf.render(view, edits, hq=True), base + ".jpg"))
                elif mode == 1:
                    dmap, _ = lf.depth_map()
                    out.append(exports.save_depth_jpeg(lf.render(view, edits, hq=True), dmap,
                                                       base + "_depth.jpg"))
                elif mode == 2:
                    out.append(exports.living_picture(lf, edits, base + ".html", title=it.name))
                elif mode == 4:
                    out.append(exports.save_package(lf, it, edits, view, base + "_lightfield.zip"))
                progress((n + 1) / len(items))
            return out

        def prog(p):
            if isinstance(p, float):
                self.progress.setVisible(True)
                self.progress.setValue(int(p * 100))
            else:
                self.status.emit("Exporting " + p)

        run_task(work, on_done=lambda r: (self.progress.setVisible(False),
                                          self.status.emit(f"Exported {len(r)} file(s) to {d}")),
                 on_error=lambda m: QMessageBox.warning(self, "Batch export", m), on_progress=prog)
