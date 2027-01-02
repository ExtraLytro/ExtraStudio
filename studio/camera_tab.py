"""Camera tab: connect (Wi-Fi or USB), browse, import, back up, delete, shoot."""
from __future__ import annotations
import os
import socket
import subprocess
import threading
import time
import numpy as np

from PySide6.QtCore import Qt, QSize, Signal, QObject, QStandardPaths, QTimer
from PySide6.QtGui import QIcon, QImage, QPixmap, QColor, QPainter
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QPushButton, QComboBox,
                               QLineEdit, QLabel, QListWidget, QListWidgetItem, QProgressBar,
                               QPlainTextEdit, QGroupBox, QFormLayout, QMessageBox,
                               QSplitter, QFileDialog, QCheckBox, QDialog, QSlider, QSpinBox,
                               QScrollArea, QInputDialog, QFrame)

from extralytro import camops, formats, hotpixel, lens, settingsdb, protocol as P
from extralytro import capture as capmod
from extralytro import shooting as S
from . import motion as MOTION
from .events import EventWatcher, new_captures
from .oncamera import OnCameraBox
from . import timelapse as TL
from .workers import CameraSession

DEFAULT_HOST = "10.100.1.1"


# -- camera-thread jobs (first arg is the current client) ---------------------

EVENT_CLOSE_PAUSE = 1.0     # s, for the camera to finish dropping the old connections


def job_connect(_cam, mode, host, old_events=None, progress=None):
    """old_events: the last connection's EventWatcher, already told to stop. The camera
    drops the command connection when it closes, so that must be over first."""
    if _cam:
        try:
            _cam.close()
        except Exception:                 # noqa: BLE001
            pass
    if old_events is not None:
        old_events.wait()
        time.sleep(EVENT_CLOSE_PAUSE)
    errors = []
    if mode in ("Auto", "USB"):
        try:
            from extralytro.usb import LytroUSBClient
            progress("Trying USB…")
            cam = LytroUSBClient().connect()
            info = cam.info()
            cam.unlock()
            return cam, info, "USB"
        except Exception as e:            # noqa: BLE001
            errors.append(f"USB: {e}")
            if mode == "USB":
                raise ConnectionError("; ".join(errors))
    from extralytro import LytroClient
    progress(f"Connecting to {host} over Wi-Fi…")
    logdir = os.path.join(os.path.expanduser("~"), ".extralytro")
    os.makedirs(logdir, exist_ok=True)
    try:
        cam = LytroClient(host=host, timeout=8, keepalive=True,
                          logfile=os.path.join(logdir, "camera.log")).connect()
        info = cam.info()
        cam.unlock()
        cam.read_uart()
    except Exception as e:                # noqa: BLE001
        errors.append(f"Wi-Fi: {e}")
        raise ConnectionError(" | ".join(errors) + "\n\nWi-Fi: join the camera's network "
                              "(lytro.camera.xxx) and wake the camera. USB: plug it in and "
                              "turn it on; Windows shows it as a 'Lytro 8GB Camera' drive.")
    return cam, info, "Wi-Fi"


def job_session_setup(cam, sync_clock, keep_awake, progress=None):
    """Run once per connection: fix the clock and pause idle power-off."""
    before = after = None
    changed = False
    try:
        capmod.clear_dark_flag(cam)       # a dark-frame shot cut short leaves it set
    except Exception:                     # noqa: BLE001
        pass
    try:
        if sync_clock:
            before, after, changed = camops.sync_clock(cam)
        else:
            before = after = camops.camera_time(cam)
    except Exception:                     # noqa: BLE001
        pass
    awake = False
    if keep_awake:
        try:
            batt = camops.battery_status(cam)
        except Exception:                 # noqa: BLE001
            batt = {}
        if not camops.awake_ok(batt):
            return before, after, changed, None     # low battery: leave idle power-off on
        try:
            camops.set_idle_timeout(cam, False)
            awake = True
        except Exception:                 # noqa: BLE001
            pass
    return before, after, changed, awake


def job_hot_pixels(cam, calib_dir, serial, progress=None):
    """Once per camera: fetch its factory dark frame (C:\\T2CALIB\\HOTPIXEL.RAW,
    16 MB, a plain read-only download) and keep the hot-pixel map made from it.
    Returns the number of hot pixels, or None if the camera has no dark frame."""
    tmp = os.path.join(calib_dir, serial, "HOTPIXEL.RAW")
    progress("First time with this camera: reading its factory dark frame (16 MB)…")
    progress(0.0)
    shown = 0

    def on_bytes(got, total):
        nonlocal shown
        pct = got * 100 // max(total, 1)
        if pct != shown:                  # USB reads arrive in small pieces
            shown = pct
            progress(pct / 100)

    status, n = camops.fetch(cam, hotpixel.DARK_PATH, tmp, progress=on_bytes)
    try:
        if status == "FAIL":
            raise RuntimeError("could not download the dark frame; will try again next connect")
        if n == 0:
            return None
        progress("Finding the camera's hot pixels…")
        return len(hotpixel.build_map(tmp, calib_dir, serial))
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


def job_lens(cam, calib_dir, serial, progress=None):
    """The camera's lens table (fetching C:\\T1CALIB\\MLACALIBRATION.TXT, 21 KB,
    once) and the current (zoom, focus). Table None: the camera has no file."""
    path = os.path.join(calib_dir, serial, "MLACALIBRATION.TXT")
    table = lens.load_table(path)
    if table is None:
        status, n = camops.fetch(cam, lens.CALIB_PATH, path)
        if status == "FAIL":
            raise RuntimeError("could not download the lens calibration")
        table = lens.load_table(path) if n else None
    return table, lens.state(cam)


def job_set_zoom(cam, table, zoom, progress=None):
    return lens.set_zoom(cam, table, zoom, progress=progress)


def job_set_focus(cam, table, focus, zoom, progress=None):
    return zoom, lens.set_focus(cam, table, focus, zoom=zoom)


BATTERY_POLL_MS = 120_000       # battery check while connected (keep-awake guard)


def job_battery(cam, progress=None):
    """Battery only (the periodic check; job_status also asks for free space)."""
    return {"battery": camops.battery_status(cam)}


def job_release_awake(cam, progress=None):
    """Low battery: give the camera its idle power-off back."""
    return camops.set_idle_timeout(cam, True)


def job_status(cam, progress=None):
    st = {}
    try:
        st["battery"] = camops.battery_status(cam)
    except Exception:                     # noqa: BLE001
        st["battery"] = {}
    try:
        st["free"] = camops.storage_free(cam)
    except Exception:                     # noqa: BLE001
        st["free"] = None
    return st


def job_settings(cam, progress=None):
    """The settings DB and its files, read-only (extralytro.settingsdb)."""
    return settingsdb.read(cam)[0]


def job_list(cam, progress=None):
    return camops.list_captures(cam)


def job_stack(cam, cap, progress=None):
    """The camera's own 12-slice refocus stack for a capture (.STK, ~200 KB)."""
    if "STK" not in cap.files:
        raise RuntimeError(f"{cap.stem} has no refocus stack on the camera")
    return cap, formats.stk_slices(cam.download_file(cap.cam_path("STK")))


class StackPreview(QDialog):
    """Shows the camera's rendered refocus slices with a focus slider."""

    def __init__(self, cap, slices, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"{cap.key} — camera preview")
        self.slices = slices
        self.img = QLabel()
        self.img.setAlignment(Qt.AlignCenter)
        self.img.setMinimumSize(640, 640)
        self.s = QSlider(Qt.Horizontal)
        self.s.setRange(0, len(slices) - 1)
        self.s.valueChanged.connect(self.show_slice)
        hint = QLabel("Slide to refocus (the camera's own refocus stack). "
                      "Import the photo for full quality, AI upscaling and depth.")
        hint.setWordWrap(True)
        hint.setStyleSheet("color:#888")
        v = QVBoxLayout(self)
        v.addWidget(self.img, 1)
        v.addWidget(self.s)
        v.addWidget(hint)
        self.s.setValue(formats.sharpest_slice(slices))
        self.show_slice(self.s.value())

    def show_slice(self, i):
        a = self.slices[i]
        h, w = a.shape[:2]
        q = QImage(a.tobytes(), w, h, 3 * w, QImage.Format_RGB888).copy()
        self.img.setPixmap(QPixmap.fromImage(q).scaled(640, 640, Qt.KeepAspectRatio,
                                                       Qt.SmoothTransformation))


def job_thumb(cam, cap, progress=None):
    for ext in ("128", "048"):
        if ext in cap.files:
            data = cam.download_file(cap.cam_path(ext))
            return cap, formats.yuyv_to_rgb(data, 128 if ext == "128" else 48)
    return cap, None


def job_import(cam, caps, library, serial, meta=None, progress=None):
    """meta: optional {cap.key: {extra item.json fields}}, e.g. bracket info."""
    done = []
    caps = sorted(caps, key=lambda c: c.key)     # a photo before its dark frame
    for i, cap in enumerate(caps):
        # the camera reuses names: its .TXT says which photo this really is
        txt = _camera_txt(cam, cap)
        d = library.dir_for_capture(serial, cap, txt)
        if txt is not None:
            os.makedirs(d, exist_ok=True)
            p = os.path.join(d, f"{cap.stem}.TXT")
            if not os.path.exists(p):
                with open(p + ".part", "wb") as f:
                    f.write(txt)
                os.replace(p + ".part", p)
        res = camops.pull(cam, cap, d,
                          progress=lambda c, ext, r: progress(f"{c.stem}.{ext}: {r[0]}"))
        item = library.finalize(d, cap.stem, serial, cap.folder)
        if meta and cap.key in meta:
            item.meta.update(meta[cap.key])
            item.save_meta()
        try:
            if library.link_dark(item):
                progress(f"{cap.stem}: dark frame paired with its photo")
        except Exception as e:            # noqa: BLE001 - the import itself worked
            progress(f"{cap.stem}: couldn't pair the dark frame ({e})")
        bad = [e for e, (s, _) in res.items() if s == "FAIL"]
        done.append((cap, bad))
        progress((i + 1) / len(caps))
    return done


def job_backup(cam, dst, progress=None):
    def cb(i, n, cap, res):
        progress(i / n)
        progress(f"[{i}/{n}] {cap.key}: " + ", ".join(f"{e}:{s}" for e, (s, _) in res.items()))
    system = []

    def sys_cb(i, n, path, status):
        system.append(status)
        progress(f"[system {i}/{n}] {path}: {status}")
    caps, total = camops.backup_all(cam, dst, progress=cb, system_progress=sys_cb)
    progress(camops.system_summary(system))
    return dst, len(caps), total, camops.system_summary(system)


def job_delete(cam, caps, library, serial, progress=None):
    out = []
    for i, cap in enumerate(caps):
        try:
            d = library.holding(serial, cap)
            if d is None:
                raise RuntimeError("not fully imported; refusing to delete")
            # same name and sizes isn't proof enough to delete: the .TXT must match
            txt = _camera_txt(cam, cap)
            with open(os.path.join(d, f"{cap.stem}.TXT"), "rb") as f:
                if txt is None or f.read() != txt:
                    raise RuntimeError("the library copy is a different photo with the "
                                       "same name; refusing to delete")
            camops.delete_capture(cam, cap, d)
            out.append((cap, None))
        except Exception as e:            # noqa: BLE001
            out.append((cap, str(e)))
        progress((i + 1) / len(caps))
    return out


def _camera_txt(cam, cap, retries=3):
    """The capture's .TXT from the camera (bytes, at its listed size), or None."""
    size = cap.files.get("TXT")
    if size is None:
        return None
    for _ in range(retries):
        try:
            data = cam.download_file(cap.cam_path("TXT"))
            if len(data) == size:
                return data
        except Exception:                 # noqa: BLE001 - retried, then sizes decide
            pass
        time.sleep(0.5)
    return None


def _new_captures(cam, since, before):
    # the camera takes ~2.5 s to write a capture; poll a little if it's late
    for _ in range(4):
        new = [c for c in camops.list_captures(cam, since) if c.key not in before]
        if new and all(c.is_lightfield for c in new):
            return new
        time.sleep(1.5)
    return new


def dark_exposure(cam, cap):
    """The photo's own shutter time and ISO, as a manual Exposure for its dark
    frame, or (None, reason) if the camera can't repeat it manually."""
    import tempfile
    from extralytro import lfp_meta
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "photo.TXT")
        with open(p, "wb") as f:
            f.write(cam.download_file(cap.cam_path("TXT")))
        info = lfp_meta.capture_info(p)
    ex = S.Exposure(manual=True, shutter=float(info["shutter_s"]), iso=int(round(info["iso"])))
    try:
        return ex.validate(), None
    except ValueError as e:
        return None, str(e)


def job_snapshot(cam, progress=None):
    """(newest folder, capture keys there): what job_shoot compares against to
    find a new picture. Taken ahead of time, the press needn't wait for it
    (listing takes ~6 s over Wi-Fi)."""
    since = camops.folders(cam)[-1]      # new shots land here or in a later folder
    return since, {c.key for c in camops.list_captures(cam, since)}


def job_shoot(cam, exposure=None, journal=None, dark=False, progress=None, snapshot=None):
    """Take a picture; with `dark`, a live dark frame at the same exposure right
    after it (extralytro.darkframe). Returns the new captures. `snapshot`: a
    job_snapshot() taken earlier, so the press happens straight away."""
    since, before = snapshot or job_snapshot(cam)
    progress(f"Shooting ({exposure.describe()})…" if exposure else "Shooting…")
    capmod.capture(cam, settle=3.0, exposure=exposure, journal=journal)
    new = _new_captures(cam, since, before)
    if not (dark and new and new[-1].is_lightfield):
        return new
    return new + [d for d, _ in shoot_darks(cam, new[-1:], journal, progress)]


def job_bracket(cam, base, count, step, journal=None, dark=False, progress=None):
    """Shoot a bracket; returns (new captures in shooting order, frame info,
    dark frames as [(capture, photo stem)]). With `dark`, a dark frame per
    photo is shot after the whole bracket, each at its photo's exposure."""
    since = camops.folders(cam)[-1]
    before = {c.key for c in camops.list_captures(cam, since)}
    offsets = S.bracket_offsets(count, step)
    frames = capmod.bracket(cam, base, offsets, journal=journal, progress=progress)
    progress("Finding the new photos…")
    new = []
    for _ in range(6):
        new = [c for c in camops.list_captures(cam, since) if c.key not in before]
        if len(new) >= len(frames) and all(c.is_lightfield for c in new):
            break
        time.sleep(1.5)
    return new, frames, (shoot_darks(cam, new, journal, progress) if dark else [])


def shoot_darks(cam, photos, journal=None, progress=None):
    """A dark frame for each photo, at its own shutter and ISO (read from its
    .TXT). Returns [(dark capture, photo key "folder/stem")]; a photo the camera
    can't repeat manually gets none. A failure (e.g. a USB reset) ends the dark
    frames but keeps what was shot."""
    progress = progress or (lambda *_: None)
    out = []
    try:
        return _shoot_darks(cam, photos, journal, progress, out)
    except Exception as e:                # noqa: BLE001
        _clear_flag_quietly(cam)
        progress(f"Dark frames stopped: {e}")
        return out


def _clear_flag_quietly(cam):
    try:
        capmod.clear_dark_flag(cam)
    except Exception:                     # noqa: BLE001 - cleared again on connect
        pass


def _shoot_darks(cam, photos, journal, progress, out):
    for i, ph in enumerate(sorted(photos, key=lambda c: c.key)):
        if not ph.is_lightfield:
            continue
        ex, why = dark_exposure(cam, ph)
        if ex is None:
            progress(f"{ph.stem}: no dark frame ({why})")
            continue
        progress(f"Dark frame {i + 1}/{len(photos)} for {ph.stem} ({ex.describe()})…")
        try:
            since = camops.folders(cam)[-1]
            before = {c.key for c in camops.list_captures(cam, since)}
            capmod.dark_frame(cam, ex, journal=journal, settle=3.0)
            got = _new_captures(cam, since, before)
        except Exception as e:            # noqa: BLE001 - the photos are safe; stop here
            _clear_flag_quietly(cam)
            progress(f"Dark frames stopped at {ph.stem}: {e}")
            break
        if len(got) == 1:
            out.append((got[0], ph.key))
        else:
            progress(f"{ph.stem}: expected one dark frame, found {[c.stem for c in got]}")
    return out


def job_master_dark(cam, exposure, count, calib_dir, serial, journal=None, progress=None):
    """Build a master dark (extralytro.darkframe) for one manual exposure:
    shoot `count` dark frames, download each one's RAW and TXT, delete it from
    the camera once both are here at the camera's sizes, then average them
    into <calib_dir>/<serial>/darks/. Returns (path, frames used, notes)."""
    import shutil
    import tempfile
    from extralytro import darkframe, lfp_meta
    notes, raws, info = [], [], None
    tmp = tempfile.mkdtemp(prefix="masterdark_")
    try:
        capmod.clear_dark_flag(cam)
        for i in range(count):
            progress(f"Dark frame {i + 1}/{count} ({exposure.describe()})…")
            since = camops.folders(cam)[-1]
            before = {c.key for c in camops.list_captures(cam, since)}
            try:
                capmod.dark_frame(cam, exposure, journal=journal, settle=3.0)
                got = _new_captures(cam, since, before)
            except Exception as e:        # noqa: BLE001 - keep what we have
                _clear_flag_quietly(cam)
                notes.append(f"stopped at frame {i + 1}: {e}")
                break
            for c in got:
                d = os.path.join(tmp, f"{i:03d}")
                os.makedirs(d)
                camops.pull(cam, c, d, exts=("RAW", "TXT"))
                sub = camops.Capture(c.folder, c.stem,
                                     {k: v for k, v in c.files.items() if k in ("RAW", "TXT")})
                txt = os.path.join(d, f"{c.stem}.TXT")
                if not camops.verified_locally(sub, d) or not darkframe.is_dark_txt(txt):
                    notes.append(f"{c.key}: not a complete dark frame; left on the camera")
                    continue
                fi = lfp_meta.capture_info(txt)
                if info is None:
                    info = fi
                elif not darkframe.exposure_matches(info, fi):
                    notes.append(f"{c.key}: different exposure; left out")
                    continue
                raws.append(os.path.join(d, f"{c.stem}.RAW"))
                for ext in c.files:       # ours, and safely here: tidy the camera
                    p = c.cam_path(ext)
                    if camops.DELETABLE.match(p):
                        cam.shell(f"del {p}", allow_dangerous=True)
            progress((i + 1) / (count + 1))
        if len(raws) < darkframe.MASTER_MIN:
            raise RuntimeError(f"only {len(raws)} dark frame(s) came out; a master needs "
                               f"at least {darkframe.MASTER_MIN}" + (f" ({notes[-1]})" if notes else ""))
        progress(f"Averaging {len(raws)} dark frames…")
        fp, level, hot = darkframe.build_master(raws)
        gain = info.get("analog_gain") or (info["iso"] / 50.0)
        path = os.path.join(calib_dir, serial, darkframe.MASTER_DIR,
                            darkframe.master_name(info["shutter_s"], gain))
        darkframe.save_master(path, fp, level, hot, {
            "frames": len(raws), "shutter_s": info["shutter_s"], "gain": gain,
            "iso": info.get("iso"), "date": info.get("date"),
            "temp_c": info.get("soc_temp_c"), "summary": darkframe.summary(level),
            "hot": int(len(hot))})
        progress(1.0)
        return path, len(raws), notes
    finally:
        _clear_flag_quietly(cam)
        shutil.rmtree(tmp, ignore_errors=True)


def bracket_meta(new, frames, when):
    """item.json 'bracket' entries, or {} if the photos can't be matched 1:1."""
    if len(new) != len(frames):
        return {}
    out = {}
    for i, (cap, fr) in enumerate(zip(new, frames)):
        exp = fr["exposure"] or fr.get("metered")
        desc = exp.describe() if exp else ""
        if fr["exposure"] is None:
            desc = f"auto (metered {desc})"
        out[cap.key] = {"bracket": {"id": when, "index": i, "count": len(frames),
                                    "ev": fr["ev"], "exposure": desc}}
    return out


def job_focus_bracket(cam, table, count, base, journal=None, macro=False, dark=False,
                      progress=None):
    """Shoot a focus bracket at the current zoom; returns (new captures, frames,
    zoom, dark frames as [(capture, photo key)]). With `dark`, a dark frame per
    photo after the whole bracket (the shutter is closed, so focus doesn't matter)."""
    since = camops.folders(cam)[-1]
    before = {c.key for c in camops.list_captures(cam, since)}
    zoom = lens.state(cam)[0]
    if zoom is None:
        raise RuntimeError("couldn't read the lens position")
    positions = capmod.focus_positions(table, zoom, count, macro=macro)
    frames = capmod.focus_bracket(cam, table, positions, base, journal=journal, macro=macro,
                                  progress=progress)
    progress("Finding the new photos…")
    new = []
    for _ in range(6):
        new = [c for c in camops.list_captures(cam, since) if c.key not in before]
        if len(new) >= len(frames) and all(c.is_lightfield for c in new):
            break
        time.sleep(1.5)
    check_focus(cam, new, frames, progress)
    return new, frames, zoom, (shoot_darks(cam, new, journal, progress) if dark else [])


FOCUS_TOLERANCE = 6      # steps between the focus asked for and the one recorded


def check_focus(cam, new, frames, progress):
    """Record each frame's focus as the camera saved it (.TXT focusStep) and
    warn about frames that missed: the camera can move focus back by itself
    before the press. The merge measures real offsets, so a missed frame is
    wasted rather than wrong."""
    import tempfile
    from extralytro import lfp_meta
    if len(new) != len(frames):
        return
    for cap, fr in zip(sorted(new, key=lambda c: c.key), frames):
        try:
            with tempfile.TemporaryDirectory() as d:
                p = os.path.join(d, "f.TXT")
                with open(p, "wb") as f:
                    f.write(cam.download_file(cap.cam_path("TXT")))
                fr["recorded"] = lfp_meta.capture_info(p).get("focus_step")
        except Exception:                 # noqa: BLE001
            continue
        if fr["recorded"] is not None and abs(fr["recorded"] - fr["focus"]) > FOCUS_TOLERANCE:
            progress(f"{cap.stem}: shot at focus {fr['recorded']}, not {fr['focus']} "
                     "(the camera moved the lens back); this frame adds little to a merge")


def focus_bracket_meta(new, frames, when, zoom):
    """item.json 'focus_bracket' entries, or {} if the photos can't be matched 1:1."""
    if len(new) != len(frames):
        return {}
    out = {}
    for i, (cap, fr) in enumerate(zip(new, frames)):
        exp = fr["exposure"] or fr.get("metered")
        desc = exp.describe() if exp else ""
        if fr["exposure"] is None:
            desc = f"auto (metered {desc})"
        out[cap.key] = {"focus_bracket": {"id": when, "index": i, "count": len(frames),
                                          "focus": fr["focus"], "zoom": zoom,
                                          "recorded_focus": fr.get("recorded"),
                                          "exposure": desc}}
    return out


def job_recover_exposure(cam, journal, progress=None):
    """Put back exposure settings left over from a shot that was interrupted."""
    return S.recover(cam, journal)


def exposure_journal(serial):
    base = QStandardPaths.writableLocation(QStandardPaths.AppLocalDataLocation)
    return os.path.join(base or os.path.expanduser("~"), f"pending_exposure_{serial}.json")


def job_liveview(cam, enable, progress=None):
    if not hasattr(cam, "_transact"):
        raise RuntimeError("Live view streams over the camera's Wi-Fi network, so it "
                           "needs a Wi-Fi connection. Join lytro.camera.xxx and connect "
                           "with Connection set to Wi-Fi.")
    cam._transact(P.live_view(enable=enable, cratio=2 if enable else 0, fps=1 if enable else 0))
    return enable


# -- live view decoder (ffmpeg, multicast H.264 from the camera) -------------

class LiveView(QObject):
    frame = Signal(QImage)
    stopped = Signal(str)

    def __init__(self, host):
        super().__init__()
        self.host = host
        self.proc = None

    def start(self):
        import imageio_ffmpeg
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect((self.host, 5678))
            local = s.getsockname()[0]
        finally:
            s.close()
        url = f"udp://224.0.0.100:10101?localaddr={local}&overrun_nonfatal=1&fifo_size=1000000"
        cmd = [imageio_ffmpeg.get_ffmpeg_exe(), "-loglevel", "error", "-fflags", "nobuffer",
               "-i", url, "-f", "image2pipe", "-vcodec", "mjpeg", "-q:v", "4", "-"]
        self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        buf, last = b"", None
        while self.proc and self.proc.poll() is None:
            chunk = self.proc.stdout.read(65536)
            if not chunk:
                break
            buf += chunk
            while True:
                s = buf.find(b"\xff\xd8")
                e = buf.find(b"\xff\xd9", s + 2)
                if s < 0 or e < 0:
                    break
                jpg = buf[s:e + 2]
                buf = buf[e + 2:]
                if jpg == last:            # ffmpeg repeats frames to fill its output rate
                    continue
                last = jpg
                img = QImage.fromData(jpg, "JPG")
                if not img.isNull():
                    self.frame.emit(img)
        err = self.proc.stderr.read().decode(errors="replace") if self.proc else ""
        self.stopped.emit(err[-300:])

    def stop(self):
        if self.proc:
            self.proc.kill()
            self.proc = None


# -- widget -----------------------------------------------------------------

class CameraTab(QWidget):
    libraryChanged = Signal()

    def __init__(self, library, settings, parent=None):
        super().__init__(parent)
        self.library = library
        self.settings = settings
        self.session = CameraSession(self)
        self.info = None
        self.caps = []
        self.live = None
        self._awake = False            # idle power-off currently paused by Studio
        self._polling = False
        self._low_warned = False
        self._events = None             # EventWatcher while connected over Wi-Fi
        self._thumbs = {}               # {_thumb_key(cap): rgb} of the listed photos
        self._known = set()             # capture keys in the last listing
        self._handled = set()           # capture keys already sent to import
        self._listed = False
        self._need_hot_pixels = False   # first connection: map still to be made
        self._event_timer = QTimer(self)    # one listing per burst of events
        self._event_timer.setSingleShot(True)
        self._event_timer.setInterval(1500)
        self._event_timer.timeout.connect(self._pictures_changed)
        self._poll = QTimer(self)
        self._poll.setInterval(BATTERY_POLL_MS)
        self._poll.timeout.connect(self._poll_battery)

        top = QHBoxLayout()
        self.mode = QComboBox()
        self.mode.addItems(["Auto", "Wi-Fi", "USB"])
        self.host = QLineEdit(settings.value("camera/host", DEFAULT_HOST))
        self.host.setMaximumWidth(140)
        self.btn_connect = QPushButton("Connect")
        self.btn_connect.clicked.connect(self.connect_camera)
        self.status = QLabel("Not connected")
        top.addWidget(QLabel("Connection:"))
        top.addWidget(self.mode)
        top.addWidget(QLabel("Camera IP:"))
        top.addWidget(self.host)
        top.addWidget(self.btn_connect)
        top.addWidget(self.status, 1)

        info_box = QGroupBox("Camera")
        f = QFormLayout(info_box)
        self.lbl = {k: QLabel("–") for k in ("serial", "firmware", "link", "battery", "free",
                                             "clock", "photos")}
        for k, name in (("serial", "Serial"), ("firmware", "Firmware"), ("link", "Connection"),
                        ("battery", "Battery"), ("free", "Free space"), ("clock", "Clock"),
                        ("photos", "Photos")):
            f.addRow(name + ":", self.lbl[k])
        self.chk_clock = QCheckBox("Set the camera's clock from this PC")
        self.chk_clock.setToolTip("The camera's clock resets to 2011 when it loses power, "
                                  "which dates new photos 2011. Checked on every connect.")
        self.chk_clock.setChecked(str(settings.value("camera/sync_clock", True)).lower()
                                  in ("true", "1"))
        self.chk_clock.toggled.connect(lambda b: settings.setValue("camera/sync_clock", b))
        self.chk_awake = QCheckBox("Keep the camera awake while connected")
        self.chk_awake.setToolTip("Pauses the camera's idle power-off (which also drops "
                                  "Wi-Fi) until you disconnect or close Studio.")
        self.chk_awake.setChecked(str(settings.value("camera/keep_awake", True)).lower()
                                  in ("true", "1"))
        self.chk_awake.toggled.connect(self._awake_toggled)
        f.addRow(self.chk_clock)
        f.addRow(self.chk_awake)

        expo = QGroupBox("Exposure for “Take a picture”")
        ef = QFormLayout(expo)
        self.exp_mode = QComboBox()
        self.exp_mode.addItems(["Auto", "Manual"])
        self.exp_mode.setToolTip(
            "Uses the camera's own manual mode for that one shot, then puts the "
            "camera's settings back, so it works as before when you use it by hand.")
        self.exp_shutter = QComboBox()
        for t in S.SHUTTER_STOPS:
            self.exp_shutter.addItem(S.shutter_label(t), t)
        self.exp_iso = QComboBox()
        for i in S.ISO_STOPS:
            self.exp_iso.addItem(str(i), i)
        self.exp_ev = QComboBox()
        for n in range(-6, 7):                     # -2..+2 EV in 1/3 stops
            ev = round(n / 3, 4)
            self.exp_ev.addItem("0 EV" if n == 0 else f"{ev:+.1f} EV", ev)
        self.exp_ev.setToolTip("Exposure compensation for auto exposure")
        self.exp_nd = QComboBox()
        for label, v in (("Auto", S.ND_AUTO), ("In (darker, ~4 stops)", S.ND_IN),
                         ("Out", S.ND_OUT)):
            self.exp_nd.addItem(label, v)
        self.exp_nd.setToolTip("The camera's built-in neutral-density filter")
        ef.addRow("Mode:", self.exp_mode)
        ef.addRow("Shutter:", self.exp_shutter)
        ef.addRow("ISO:", self.exp_iso)
        self.exp_bracket = QComboBox()
        self.exp_bracket.addItem("Off", 1)
        for n in S.BRACKET_COUNTS:
            self.exp_bracket.addItem(f"{n} shots", n)
        self.exp_bracket.setToolTip(
            "Several shots at different exposures, a few seconds apart (e.g. for HDR). "
            "In Auto, the first shot meters the scene and the others are manual steps "
            "around it; in Manual, they step around the shutter/ISO above.")
        self.exp_step = QComboBox()
        for st, label in zip(S.BRACKET_STEPS, ("1/3 EV", "2/3 EV", "1 EV", "2 EV")):
            self.exp_step.addItem(label, st)
        ef.addRow("Compensation:", self.exp_ev)
        ef.addRow("ND filter:", self.exp_nd)
        ef.addRow("Bracket:", self.exp_bracket)
        ef.addRow("Bracket step:", self.exp_step)
        self.chk_dark = QCheckBox("Dark frames (shutter closed, same exposure)")
        self.chk_dark.setToolTip(
            "Right after the picture the camera takes a second one at the same shutter "
            "and ISO with its shutter kept closed (no lens cap needed). Decoding then "
            "uses the real black level of that exposure, per colour channel, and "
            "repairs the extra hot pixels of long exposures. Worth it for long or "
            "high-ISO shots in low light; doubles the shooting time. Exposure and focus "
            "brackets get one per frame, shot after the bracket (the merges use them); "
            "a time-lapse gets one right after each frame.")
        self.chk_dark.setChecked(str(self.settings.value("shoot/dark", False)).lower()
                                 in ("true", "1"))
        self.chk_dark.toggled.connect(lambda on: self.settings.setValue("shoot/dark", on))
        ef.addRow("", self.chk_dark)
        self.btn_master = QPushButton("Build master dark…")
        self.btn_master.setToolTip(
            "Average many dark frames at the manual shutter and ISO set above. Photos "
            "at that exposure then get the sensor's fixed noise pattern subtracted "
            "pixel by pixel (a single dark frame is too noisy for that). The dark "
            "frames are deleted from the camera once downloaded.")
        self.btn_master.clicked.connect(self.build_master_dark)
        ef.addRow("", self.btn_master)
        self._load_exposure()
        for w in (self.exp_mode, self.exp_shutter, self.exp_iso, self.exp_ev, self.exp_nd,
                  self.exp_bracket, self.exp_step):
            w.currentIndexChanged.connect(self._exposure_changed)

        tlbox = QGroupBox("Time-lapse")
        tf = QFormLayout(tlbox)
        self.tl_interval = QComboBox()
        for s in TL.INTERVALS:
            self.tl_interval.addItem(TL.interval_label(s), s)
        self.tl_count = QSpinBox()
        self.tl_count.setRange(0, 9999)
        self.tl_count.setSpecialValueText("until stopped")
        self.tl_count.setToolTip("Number of frames (0 = until you stop it)")
        self.btn_tl = QPushButton("Start time-lapse")
        self.btn_tl.setToolTip(
            "Takes a picture at every interval with the exposure settings above (one "
            "shot each, bracketing off) and imports it if 'Import after shooting' is "
            "on. Stops by itself when the battery is low and not charging or the "
            "camera is nearly full. Keep the camera on USB power for long runs. "
            "Each frame takes about 20 s over USB; if one runs past the next "
            "interval, the next frame is taken straight away.")
        self.tl_status = QLabel("")
        self.tl_status.setWordWrap(True)
        tf.addRow("Every:", self.tl_interval)
        tf.addRow("Frames:", self.tl_count)
        tf.addRow(self.btn_tl)
        tf.addRow(self.tl_status)
        self._select(self.tl_interval, float(settings.value("timelapse/interval", 60)))
        self.tl_count.setValue(int(settings.value("timelapse/count", 30)))
        self.tl_interval.currentIndexChanged.connect(
            lambda *_: settings.setValue("timelapse/interval", self.tl_interval.currentData()))
        self.tl_count.valueChanged.connect(lambda v: settings.setValue("timelapse/count", v))
        self.btn_tl.clicked.connect(self.toggle_timelapse)
        self.tl = None
        self._tl_tick = QTimer(self)
        self._tl_tick.setInterval(1000)
        self._tl_tick.timeout.connect(self._timelapse_tick)

        lensbox = QGroupBox("Lens")
        lf = QFormLayout(lensbox)
        self.zoom = QSlider(Qt.Horizontal)
        self.zoom.setEnabled(False)
        self.zoom.setToolTip(
            "Optical zoom: wide on the left, telephoto on the right. The camera refocuses "
            "to its usual range for the new zoom (light fields are refocused later).")
        self.zoom_label = QLabel("–")
        self.focus = QSlider(Qt.Horizontal)
        self.focus.setEnabled(False)
        self.focus.setToolTip(
            "Where the refocus range sits: far (the camera's default, from infinity) "
            "on the left, near on the right. At long zoom, move it right for subjects "
            "a few metres away. Resets to far when you zoom.")
        lf.addRow("Zoom:", self.zoom)
        lf.addRow("Focus:", self.focus)
        lf.addRow("", self.zoom_label)
        self.fb_count = QComboBox()
        for n in (3, 5, 7):
            self.fb_count.addItem(f"{n} shots", n)
        self.fb_count.setCurrentIndex(max(0, self.fb_count.findData(
            int(settings.value("lens/focus_bracket", 3)))))
        self.fb_count.currentIndexChanged.connect(
            lambda *_: settings.setValue("lens/focus_bracket", self.fb_count.currentData()))
        self.btn_fb = QPushButton("Take a focus bracket")
        self.btn_fb.setToolTip(
            "Several shots at the current zoom with focus stepped from far to near, "
            "all at one exposure (the first shot meters in Auto), to cover more depth "
            "than one light field refocuses over. Focus is put back afterwards.")
        self.chk_macro = QCheckBox("Macro")
        self.chk_macro.setToolTip(
            "Step focus closer than the lens calibration covers, for subjects a few "
            "centimetres from the lens (up to about 75 focus steps further at 1x). "
            "A frog touching the lens was sharp only this way.")
        self.chk_macro.setChecked(str(settings.value("lens/macro", False)).lower() in ("true", "1"))
        self.chk_macro.toggled.connect(lambda on: settings.setValue("lens/macro", on))
        fbrow = QHBoxLayout()
        fbrow.addWidget(self.fb_count)
        fbrow.addWidget(self.chk_macro)
        fbrow.addWidget(self.btn_fb, 1)
        lf.addRow("Bracket:", fbrow)
        self.btn_fb.clicked.connect(self.shoot_focus_bracket)
        self.lens_table = None
        self._zoom_busy = False
        self._zoom_apply = QTimer(self)
        self._zoom_apply.setSingleShot(True)
        self._zoom_apply.setInterval(400)
        self._zoom_apply.timeout.connect(self._apply_zoom)
        self.zoom.valueChanged.connect(self._zoom_moved)
        self.zoom.sliderReleased.connect(self._zoom_apply.start)
        self.lens_pos = (None, None)
        self.focus.valueChanged.connect(self._focus_moved)
        self.focus.sliderReleased.connect(self._zoom_apply.start)

        self.btn_refresh = QPushButton("Refresh")
        self.btn_import_sel = QPushButton("Import selected")
        self.btn_import_new = QPushButton("Import all new")
        self.btn_backup = QPushButton("Back up everything…")
        self.btn_delete = QPushButton("Delete selected…")
        self.btn_delete.setToolTip("Delete the selected photos from the camera")
        self.btn_shoot = QPushButton("Take a picture")
        self.btn_live = QPushButton("Live view")
        self.btn_live.setToolTip("Experimental, Wi-Fi only")
        self.btn_settings = QPushButton("Camera settings…")
        self.btn_settings.setToolTip("Browse the camera's settings database (read-only)")
        self.chk_autoimport = QCheckBox("Import new photos")
        self.chk_autoimport.setToolTip("Import photos taken from Studio, and over Wi-Fi also photos "
                                       "taken with the camera's own shutter button "
                                       "(that part is experimental)")
        self.chk_autoimport.setChecked(True)
        # along the top, so they're in reach whatever the settings below are scrolled to
        self.actions = QWidget()
        av = QHBoxLayout(self.actions)
        av.setContentsMargins(0, 0, 0, 0)
        for group in ((self.btn_shoot, self.btn_live, self.chk_autoimport),
                      (self.btn_import_new, self.btn_import_sel, self.btn_delete,
                       self.btn_refresh),
                      (self.btn_backup, self.btn_settings)):
            if av.count():
                line = QFrame()
                line.setFrameShape(QFrame.VLine)
                line.setFrameShadow(QFrame.Sunken)
                av.addWidget(line)
            for b in group:
                av.addWidget(b)
        av.addStretch(1)
        bold = self.btn_shoot.font()
        bold.setBold(True)
        self.btn_shoot.setFont(bold)
        self.btn_refresh.clicked.connect(self.refresh)
        self.btn_import_sel.clicked.connect(lambda: self.import_caps(self.selected()))
        self.btn_import_new.clicked.connect(
            lambda: self.import_caps([c for c in self.caps if not self.in_library(c)]))
        self.btn_backup.clicked.connect(self.backup)
        self.btn_delete.clicked.connect(self.delete_selected)
        self.btn_shoot.clicked.connect(self.shoot)
        self._exposure_changed()
        self.btn_live.clicked.connect(self.toggle_live)
        self.btn_settings.clicked.connect(self.show_settings)
        self.settings_dialog = None

        left = QWidget()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 0, 0)
        lv.addWidget(info_box)
        lv.addWidget(expo)
        lv.addWidget(tlbox)
        lv.addWidget(lensbox)
        self.oncam = OnCameraBox(lambda fn, *a, **k: self.session.submit(fn, *a, **k),
                                 self.say, lambda: self.lens_table, self)
        lv.addWidget(self.oncam)
        self.live_label = QLabel()
        self.live_label.setVisible(False)       # until the first frame
        self.live_label.setAlignment(Qt.AlignCenter)
        mrow = QHBoxLayout()
        self.chk_motion = QCheckBox("Shoot when something moves")
        self.chk_motion.setToolTip(
            "Watches the live view (Wi-Fi only; start it first) and takes a picture, "
            "with the exposure set above, when enough of the frame changes. One picture "
            "per movement, at most one every 5 s; the picture takes ~2.5 s, so fast "
            "things may be gone by then.")
        self.motion_sens = QComboBox()
        for name in MOTION.SENSITIVITY:
            self.motion_sens.addItem(name)
        self.motion_sens.setCurrentText("Medium")
        self.motion_max = QSpinBox()
        self.motion_max.setRange(1, 999)
        self.motion_max.setValue(20)
        self.motion_max.setPrefix("max ")
        self.motion_max.setSuffix(" shots")
        for w in (self.chk_motion, self.motion_sens, self.motion_max):
            mrow.addWidget(w)
        lv.addLayout(mrow)
        self.motion_status = QLabel("")
        lv.addWidget(self.motion_status)
        self.motion = None             # MotionDetector while armed
        self.motion_shots = 0
        self.motion_busy = False
        self.chk_motion.toggled.connect(self.arm_motion)
        self.motion_sens.currentTextChanged.connect(
            lambda t: self.motion and setattr(self.motion, "area", MOTION.SENSITIVITY[t]))

        self.grid = QListWidget()
        self.grid.setViewMode(QListWidget.IconMode)
        self.grid.setIconSize(QSize(128, 128))
        self.grid.setGridSize(QSize(150, 168))
        self.grid.setResizeMode(QListWidget.Adjust)
        self.grid.setSelectionMode(QListWidget.ExtendedSelection)
        self.grid.setMovement(QListWidget.Static)
        self.grid.itemDoubleClicked.connect(self.preview)
        self.grid.setToolTip("Double-click a photo for a larger preview")

        scroll = QScrollArea()            # the controls outgrow small windows
        scroll.setWidget(left)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        # wide enough that nothing in it is cut off (there's no sideways scrolling)
        scroll.setMinimumWidth(left.minimumSizeHint().width()
                               + scroll.verticalScrollBar().sizeHint().width())
        side = QWidget()                  # live view stays put above the scrolling settings
        sv = QVBoxLayout(side)
        sv.setContentsMargins(0, 0, 0, 0)
        sv.addWidget(self.live_label)
        sv.addWidget(scroll, 1)
        split = QSplitter()
        split.addWidget(side)
        split.addWidget(self.grid)
        split.setStretchFactor(1, 1)
        split.setSizes([280, 900])

        self.progress = QProgressBar()
        self.progress.setVisible(False)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumHeight(110)

        v = QVBoxLayout(self)
        v.addLayout(top)
        v.addWidget(self.actions)
        v.addWidget(split, 1)
        v.addWidget(self.progress)
        v.addWidget(self.log)
        self._set_enabled(False)

    # -- helpers -------------------------------------------------------
    def _set_enabled(self, on):
        busy = self.tl is not None and not self.tl.stopped    # a time-lapse owns the camera
        for b in (self.btn_refresh, self.btn_import_sel, self.btn_import_new, self.btn_backup,
                  self.btn_delete, self.btn_shoot, self.btn_live, self.btn_settings,
                  self.btn_master):
            b.setEnabled(on and not busy)
        self.btn_tl.setEnabled(on)
        if hasattr(self, "oncam"):
            self.oncam.set_enabled(on and not busy)
        lens_ok = on and not busy and self.lens_table is not None and not self._zoom_busy
        self.zoom.setEnabled(lens_ok)
        self.focus.setEnabled(lens_ok and self.lens_pos[0] is not None)
        self.btn_fb.setEnabled(lens_ok)
        self.fb_count.setEnabled(lens_ok)
        self.chk_macro.setEnabled(lens_ok)

    def say(self, msg):
        self.log.appendPlainText(str(msg))

    # -- exposure ------------------------------------------------------
    @staticmethod
    def _select(combo, value):
        best = min(range(combo.count()), key=lambda i: abs(combo.itemData(i) - value))
        combo.setCurrentIndex(best)

    def _load_exposure(self):
        st = self.settings
        self.exp_mode.setCurrentIndex(1 if str(st.value("shoot/manual", False)).lower()
                                      in ("true", "1") else 0)
        self._select(self.exp_shutter, float(st.value("shoot/shutter", 1 / 60)))
        self._select(self.exp_iso, float(st.value("shoot/iso", 200)))
        self._select(self.exp_ev, float(st.value("shoot/ev", 0.0)))
        nd = st.value("shoot/nd", S.ND_AUTO)
        self.exp_nd.setCurrentIndex(max(0, self.exp_nd.findData(nd)))
        self.exp_bracket.setCurrentIndex(max(0, self.exp_bracket.findData(
            int(st.value("shoot/bracket", 1)))))
        self._select(self.exp_step, float(st.value("shoot/bracket_step", 1.0)))

    def _exposure_changed(self, *_):
        manual = self.exp_mode.currentIndex() == 1
        self.exp_shutter.setEnabled(manual)
        self.exp_iso.setEnabled(manual)
        self.exp_ev.setEnabled(not manual)
        n = self.exp_bracket.currentData()
        self.exp_step.setEnabled(n > 1)
        self.btn_shoot.setText(f"Take a bracket ({n} shots)" if n > 1 else "Take a picture")
        self.settings.setValue("shoot/bracket", n)
        self.settings.setValue("shoot/bracket_step", self.exp_step.currentData())
        e = self.exposure()
        self.settings.setValue("shoot/manual", e.manual)
        self.settings.setValue("shoot/shutter", e.shutter)
        self.settings.setValue("shoot/iso", e.iso)
        self.settings.setValue("shoot/ev", e.ev)
        self.settings.setValue("shoot/nd", e.nd)

    def exposure(self) -> S.Exposure:
        return S.Exposure(manual=self.exp_mode.currentIndex() == 1,
                          shutter=self.exp_shutter.currentData(),
                          iso=self.exp_iso.currentData(),
                          ev=self.exp_ev.currentData(),
                          nd=self.exp_nd.currentData())

    def _prog(self, p):
        if isinstance(p, (int, float)):
            self.progress.setVisible(True)
            self.progress.setValue(int(p * 100))
        else:
            self.say(p)
            self.status.setText(str(p)[:90])

    def _err(self, msg):
        self.progress.setVisible(False)
        self.say("ERROR: " + msg)
        self.status.setText("Error — see log")
        QMessageBox.warning(self, "Camera", msg)

    @property
    def serial(self):
        return (self.info or {}).get("serial") or "Camera"

    def in_library(self, cap):
        # every file at the camera's size: an older photo with a reused name differs
        return self.library.holding(self.serial, cap) is not None

    def selected(self):
        return [it.data(Qt.UserRole) for it in self.grid.selectedItems()]

    # -- actions -------------------------------------------------------
    def connect_camera(self):
        self.settings.setValue("camera/host", self.host.text().strip())
        self.status.setText("Connecting…")
        self.btn_connect.setEnabled(False)

        def done(res):
            cam, info, link = res
            self.session.worker.cam = cam
            self.info = info
            self.btn_connect.setEnabled(True)
            self.btn_connect.setText("Reconnect")
            self.lbl["serial"].setText(info.get("serial", "?"))
            self.lbl["firmware"].setText(f"{info.get('fw_ver', '')} {info.get('sw_ver', '')}".strip())
            self.lbl["link"].setText(link)
            self.status.setText(f"Connected ({link}) — unlocked")
            self.say(f"Connected over {link}: {info}")
            self._set_enabled(True)
            self.session.submit(job_session_setup, self.chk_clock.isChecked(),
                                self.chk_awake.isChecked(), on_done=self._show_setup,
                                on_error=lambda m: self.say("Session setup: " + m))
            self.session.submit(job_recover_exposure, exposure_journal(info.get("serial", "")),
                                on_done=self._show_recovered,
                                on_error=lambda m: self.say("Exposure settings: " + m))
            self.session.submit(job_status, on_done=self._show_status, on_error=self.say)
            self._listed = False
            self.refresh()
            self._watch_events(link)
            serial = info.get("serial", "")
            if serial:
                self.session.submit(job_lens, self.library.calibration_dir, serial,
                                    on_done=self._show_lens,
                                    on_error=lambda m: self.say("Lens: " + m))
            # started by the first listing, behind its thumbnails
            self._need_hot_pixels = bool(serial) and hotpixel.for_serial(serial) is None
            self._poll.start()

        def err(msg):
            self.btn_connect.setEnabled(True)
            self._err(msg)

        old_events, self._events = self._events, None
        if old_events is not None:
            old_events.stop()
        self.session.submit(job_connect, self.mode.currentText(), self.host.text().strip(),
                            old_events=old_events, on_done=done, on_error=err, on_progress=self._prog)

    # -- lens ----------------------------------------------------------
    def _show_lens(self, res):
        table, (z, f) = res
        self.lens_table = table
        if table is None:
            self.zoom_label.setText("no lens calibration on this camera")
            self._set_enabled(True)
            return
        lo, hi = table.zoom_range
        self.zoom.blockSignals(True)
        self.zoom.setRange(lo, hi)
        self.zoom.setSingleStep(5)
        self.zoom.setPageStep(50)
        if z is not None:
            self.zoom.setValue(self._zoom_to_slider(z))
        self.zoom.blockSignals(False)
        self._set_lens_pos(z, f)
        self._set_enabled(True)

    def _zoom_to_slider(self, z):      # wide (high step) on the left
        lo, hi = self.lens_table.zoom_range
        return lo + hi - int(z)

    def _set_lens_pos(self, z, f):
        """The lens reached (zoom, focus): labels and the focus slider's range."""
        self.lens_pos = (z, f)
        if z is not None and self.lens_table is not None:
            lo, hi = self.lens_table.focus_range(z)
            self.focus.blockSignals(True)
            self.focus.setRange(lo, hi)
            self.focus.setSingleStep(5)
            self.focus.setPageStep(max(5, (hi - lo) // 8))
            if f is not None:
                self.focus.setValue(int(f))
            self.focus.blockSignals(False)
        self._show_zoom(z, f)

    def _show_zoom(self, z, f=None, pending=False):
        if z is None:
            self.zoom_label.setText("position unknown")
            return
        lo, hi = self.lens_table.zoom_range
        end = " (wide end)" if z >= hi else " (telephoto end)" if z <= lo else ""
        txt = f"step {z}{end}" + (f", focus {f}" if f is not None else "")
        if f is not None and self.lens_table is not None:
            inf = self.lens_table.infinity_focus(z)
            near = self.lens_table.focus_range(z)[1]
            txt += " (far)" if abs(f - inf) <= 3 else " (near)" if f >= near - 3 else ""
        self.zoom_label.setText(txt + (" …" if pending else ""))

    def _zoom_moved(self, v):
        if self.lens_table is None:
            return
        self._show_zoom(self._zoom_to_slider(v), pending=True)
        if not self.zoom.isSliderDown():
            self._zoom_apply.start()      # keyboard / click: apply after a pause

    def _focus_moved(self, v):
        if self.lens_table is None or self.lens_pos[0] is None:
            return
        self._show_zoom(self.lens_pos[0], v, pending=True)
        if not self.focus.isSliderDown():
            self._zoom_apply.start()

    def _apply_zoom(self):
        """Move the lens to what the sliders say: zoom first (which resets focus to
        far), otherwise focus."""
        if self.lens_table is None or self._zoom_busy or self.session.cam is None:
            return
        target = self._zoom_to_slider(self.zoom.value())
        if target == self.lens_pos[0]:
            if self.focus.value() == self.lens_pos[1]:
                return
            job = (job_set_focus, self.lens_table, self.focus.value(), target)
        else:
            job = (job_set_zoom, self.lens_table, target)
        self._zoom_busy = True
        self._set_enabled(True)

        def done(res):
            self._zoom_busy = False
            z, f = res
            zoomed = z != self.lens_pos[0]
            self._set_lens_pos(z, f)
            self.say(f"Zoomed to step {z} (focus {f})." if zoomed else f"Focus at step {f}.")
            self._set_enabled(True)
            if self._zoom_to_slider(self.zoom.value()) != z or (
                    not zoomed and self.focus.value() != f):     # moved again meanwhile
                self._zoom_apply.start()

        def failed(msg):
            self._zoom_busy = False
            self.say("Zoom: " + msg)
            self._set_enabled(True)

        self.session.submit(*job, on_done=done, on_error=failed, on_progress=self._prog)

    def _hot_pixels_over(self):
        self.progress.setVisible(False)
        self.status.setText(f"{len(self.caps)} photos on camera")

    def _hot_pixels_failed(self, msg):
        self._hot_pixels_over()
        self.say("Hot-pixel map: " + msg)

    def _show_hot_pixels(self, n):
        self._hot_pixels_over()
        if n is None:
            self.say("This camera has no factory dark frame; photos are decoded without "
                     "hot-pixel repair.")
        else:
            self.say(f"Saved this camera's hot-pixel map ({n} pixels). Its photos are "
                     "re-decoded with them repaired the next time they open.")

    def _show_recovered(self, saved):
        if saved:
            self.say("A shot was interrupted last time; put the camera's own exposure "
                     f"settings back: {saved}")

    def _show_status(self, st):
        b = st.get("battery") or {}
        self.lbl["battery"].setText(camops.describe_battery(b))
        if b.get("temp_c") is not None:
            self.lbl["battery"].setToolTip(f"Temperature {b['temp_c']:.0f} °C, "
                                           f"current {b.get('amps', 0):+.2f} A\n"
                                           "The percentage is the one on the camera's screen")
        low = not camops.awake_ok(b)
        if low and not self._low_warned:
            self.say("Battery is low — charge the camera before a long import or backup.")
        self._low_warned = low
        if low and self._awake:
            self._awake = False
            self.session.submit(
                job_release_awake,
                on_done=lambda r: self.say(
                    f"Battery under {camops.LOW_BATTERY}% and not charging: the camera's "
                    "idle power-off is back on, so it can switch itself off."),
                on_error=self.say)
        if "free" in st:                 # the periodic battery check leaves it out
            fr = st["free"]
            self.lbl["free"].setText(f"{fr / 1e9:.2f} GB" if fr else "unknown")

    def _poll_battery(self):
        """Every BATTERY_POLL_MS while connected: refresh the battery (keep-awake guard)."""
        if self.session.cam is None or self._polling:
            return
        self._polling = True

        def done(st):
            self._polling = False
            self._show_status(st)

        def failed(msg):
            self._polling = False

        self.session.submit(job_battery, on_done=done, on_error=failed)

    def refresh(self):
        self.status.setText("Listing photos…")
        self.session.submit(job_list, on_done=self._show_list, on_error=self._err)
        self.session.submit(job_status, on_done=self._show_status, on_error=self.say)

    # -- push events (Wi-Fi) ---------------------------------------------
    def _watch_events(self, link):
        if self._events is not None:
            self._events.stop()
            self._events = None
        if link != "Wi-Fi":
            return
        w = EventWatcher(self.host.text().strip())
        w.picturesChanged.connect(lambda _name: self._event_timer.start())
        w.state.connect(self._event_state)
        w.start()
        self._events = w

    def _event_state(self, what):
        if what == "listening":
            self.say("Listening for new pictures from the camera")
        else:
            self.say("Camera events: " + what)

    def _pictures_changed(self):
        """A picture was taken or deleted on the camera: list again and import
        the new ones (if auto-import is on). Waits for the first listing."""
        if not self._listed or self.session.worker.cam is None:
            return

        def done(caps):
            new = new_captures(caps, self._known, self._handled)
            self._show_list(caps)
            if new:
                self.say(f"New on the camera: {[c.stem for c in new]}")
                if self.chk_autoimport.isChecked():
                    self.import_caps(new)

        self.session.submit(job_list, on_done=done, on_error=self._err)

    def preview(self, it):
        cap = it.data(Qt.UserRole)
        self.status.setText(f"Fetching the camera's preview of {cap.stem}…")

        def done(res):
            c, slices = res
            self.status.setText(f"{c.stem}: camera preview")
            StackPreview(c, slices, self).exec()

        self.session.submit(job_stack, cap, on_done=done, on_error=self._err)

    def _show_list(self, caps):
        self.caps = caps
        self._known = {c.key for c in caps}
        first, self._listed = not self._listed, True
        self.grid.clear()
        self._items = {}
        have, self._thumbs = self._thumbs, {}       # forget photos that are gone
        self.lbl["photos"].setText(str(len(caps)))
        ph = QPixmap(128, 128)
        ph.fill(QColor(60, 60, 60))
        for cap in caps:
            it = QListWidgetItem(QIcon(ph), self._label(cap))
            it.setData(Qt.UserRole, cap)
            it.setToolTip(f"{cap.key}\n" + "\n".join(f"{e}: {s:,} B" for e, s in cap.files.items()))
            self.grid.addItem(it)
            self._items[cap.key] = it
            rgb = have.get(self._thumb_key(cap))
            if rgb is not None:
                self._set_thumb((cap, rgb))
            else:
                self.session.submit(job_thumb, cap, on_done=self._set_thumb)
        self.status.setText(f"{len(caps)} photos on camera")
        if first and self.chk_autoimport.isChecked():
            cut_short = [c for c in caps if self.library.unfinished(self.serial, c)]
            if cut_short:
                self.say(f"Finishing an import that was cut short: {[c.stem for c in cut_short]}")
                self.import_caps(cut_short)
        if self._need_hot_pixels:
            self._need_hot_pixels = False
            self.session.submit(job_hot_pixels, self.library.calibration_dir, self.serial,
                                on_done=self._show_hot_pixels, on_progress=self._prog,
                                on_error=self._hot_pixels_failed)

    def _label(self, cap):
        return f"{cap.stem}\n{'✓ in library' if self.in_library(cap) else 'not imported'}"

    def _thumb_key(self, cap):
        """The camera reuses names, so the file sizes say whether it's the same photo."""
        return self.serial, cap.key, tuple(sorted(cap.files.items()))

    def _set_thumb(self, res):
        cap, rgb = res
        it = self._items.get(cap.key)
        if it is None or rgb is None:
            return
        self._thumbs[self._thumb_key(cap)] = rgb
        h, w = rgb.shape[:2]
        img = QImage(rgb.tobytes(), w, h, 3 * w, QImage.Format_RGB888).copy()
        pm = QPixmap.fromImage(img).scaled(128, 128, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        if self.in_library(cap):
            p = QPainter(pm)
            p.setBrush(QColor(40, 170, 90))
            p.setPen(Qt.NoPen)
            p.drawEllipse(104, 4, 20, 20)
            p.end()
        it.setIcon(QIcon(pm))

    def _relabel(self):
        for cap in self.caps:
            it = self._items.get(cap.key)
            if it:
                it.setText(self._label(cap))

    def import_caps(self, caps, meta=None):
        if not caps:
            self.say("Nothing to import.")
            return
        self._handled.update(c.key for c in caps)
        self.say(f"Importing {len(caps)} photo(s) into {self.library.root}")

        def done(res):
            self.progress.setVisible(False)
            bad = [(c.stem, b) for c, b in res if b]
            self.say(f"Imported {len(res)} photo(s)." + (f" Problems: {bad}" if bad else ""))
            self.status.setText("Import finished")
            self._relabel()
            self.libraryChanged.emit()

        self.session.submit(job_import, caps, self.library, self.serial, meta,
                            on_done=done, on_error=self._err, on_progress=self._prog)

    def backup(self):
        default = os.path.join(self.library.root, "_camera_backups", self.serial)
        d = QFileDialog.getExistingDirectory(self, "Back up the whole camera to…", default)
        if not d:
            return
        self.say(f"Backing up everything to {d} (resumable — re-run to continue)")

        def done(res):
            self.progress.setVisible(False)
            dst, n, total, system = res
            head = "Backup NOT complete" if "NOT COMPLETE" in system else "Backup complete"
            self.say(f"{head}: {n} captures, {total / 1e6:.1f} MB new → {dst}")
            QMessageBox.information(self, "Backup", f"{head}.\n{n} captures in\n{dst}\n\n{system}")

        self.session.submit(job_backup, d, on_done=done, on_error=self._err,
                            on_progress=self._prog)

    def delete_selected(self):
        caps = self.selected()
        if not caps:
            return
        not_backed = [c for c in caps if self.library.holding(self.serial, c) is None]
        if not_backed:
            QMessageBox.warning(self, "Delete", "These photos are not fully imported yet, so they "
                                "will not be deleted:\n" + ", ".join(c.stem for c in not_backed)
                                + "\n\nImport them first.")
            caps = [c for c in caps if c not in not_backed]
            if not caps:
                return
        r = QMessageBox.question(
            self, "Delete from camera",
            f"Permanently delete {len(caps)} photo(s) from the camera?\n\n"
            "Every file of each one is in your library at its full size. Deleting on the "
            "camera cannot be undone.\n\nFirst time? Try a single photo, then restart the "
            "camera and check it still browses normally.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if r != QMessageBox.Yes:
            return

        def done(res):
            self.progress.setVisible(False)
            for cap, err in res:
                self.say(f"{cap.stem}: {'deleted' if not err else 'FAILED ' + err}")
            self.refresh()

        self.session.submit(job_delete, caps, self.library, self.serial,
                            on_done=done, on_error=self._err, on_progress=self._prog)

    def shoot(self):
        def done(new):
            self.say(f"New capture(s): {[c.stem for c in new] or 'none detected'}")
            if new and self.chk_autoimport.isChecked():
                self.import_caps(new)
            self.refresh()

        exp = self.exposure()
        count = self.exp_bracket.currentData()
        if count > 1:
            self._shoot_bracket(exp, count, self.exp_step.currentData())
            return
        # plain auto with nothing changed: leave the camera's settings alone entirely
        plain = not exp.manual and exp.ev == 0 and exp.nd == S.ND_AUTO
        self.session.submit(job_shoot, None if plain else exp,
                            exposure_journal(self.serial), self.chk_dark.isChecked(),
                            on_done=done, on_error=self._err, on_progress=self._prog)

    def _shoot_bracket(self, exp, count, step):
        when = time.strftime("%Y-%m-%dT%H:%M:%S")

        def done(res):
            new, frames, darks = res
            evs = ", ".join(f"{f['ev']:+.2g}" for f in frames)
            self.say(f"Bracket: {len(frames)} frames ({evs} EV) → "
                     f"{[c.stem for c in new] or 'no new photos found'}")
            for f in frames:
                if f["exposure"] is None:
                    self.say(f"  metered: {f['metered'].describe()}")
            meta = bracket_meta(new, frames, when)
            if new and not meta:
                self.say("Couldn't match the new photos to the bracket frames one-to-one, "
                         "so they're imported without bracket labels.")
            if darks:
                self.say(f"  dark frames: {[d.stem for d, _ in darks]}")
            for d, stem in darks:
                meta[d.key] = {"dark_of": stem}       # "folder/stem"
            if new and self.chk_autoimport.isChecked():
                self.import_caps(new + [d for d, _ in darks], meta=meta)
            self.refresh()

        self.session.submit(job_bracket, exp, count, step, exposure_journal(self.serial),
                            self.chk_dark.isChecked(), on_done=done, on_error=self._err, on_progress=self._prog)

    def shoot_focus_bracket(self):
        if self.lens_table is None:
            return
        when = time.strftime("%Y-%m-%dT%H:%M:%S")
        count = self.fb_count.currentData()
        self._zoom_busy = True               # the lens is ours until it's done
        self._set_enabled(True)

        def finish():
            self._zoom_busy = False
            self._set_enabled(True)

        def done(res):
            new, frames, zoom, darks = res
            finish()
            steps = ", ".join(str(f["focus"]) for f in frames)
            self.say(f"Focus bracket at zoom {zoom}: {len(frames)} frames (focus {steps}) → "
                     f"{[c.stem for c in new] or 'no new photos found'}")
            for f in frames:
                if f["exposure"] is None:
                    self.say(f"  metered: {f['metered'].describe()}")
            meta = focus_bracket_meta(new, frames, when, zoom)
            if new and not meta:
                self.say("Couldn't match the new photos to the bracket frames one-to-one, "
                         "so they're imported without focus-bracket labels.")
            if darks:
                self.say(f"  dark frames: {[d.stem for d, _ in darks]}")
            for d, key in darks:
                meta[d.key] = {"dark_of": key}        # "folder/stem"
            if new and self.chk_autoimport.isChecked():
                self.import_caps(new + [d for d, _ in darks], meta=meta)
            self.refresh()

        def failed(msg):
            finish()
            self._err(msg)

        self.session.submit(job_focus_bracket, self.lens_table, count, self.exposure(),
                            exposure_journal(self.serial), self.chk_macro.isChecked(),
                            self.chk_dark.isChecked(), on_done=done, on_error=failed,
                            on_progress=self._prog)

    # -- time-lapse ----------------------------------------------------
    def toggle_timelapse(self):
        if self.tl is not None and not self.tl.stopped:
            self.tl.stop("stopped by you")
            self.say("Time-lapse: stopping" + (" after the current frame…" if self.tl.busy
                                               else "."))
            self._timelapse_tick()
            return
        if self.session.cam is None:
            return
        if self.exp_bracket.currentData() > 1:
            QMessageBox.information(self, "Time-lapse", "Turn bracketing off (Exposure → "
                                    "Bracket: Off) to shoot a time-lapse.")
            return
        exp = self.exposure()
        plain = not exp.manual and exp.ev == 0 and exp.nd == S.ND_AUTO
        self._tl_exposure = None if plain else exp
        self.tl = TL.Timelapse(self.tl_interval.currentData(), self.tl_count.value())
        self._tl_dark = self.chk_dark.isChecked()
        if not self._awake:
            self.say("Note: the camera's idle power-off is on, so it may switch itself "
                     "off between frames (Keep the camera awake is off, or the battery is low).")
        self.say(f"Time-lapse started: {self.tl.describe()}, "
                 f"{'auto exposure' if plain else exp.describe()}"
                 f"{', a dark frame after each frame' if self._tl_dark else ''}.")
        if self._tl_dark and self.tl.interval < TL.DARK_MIN_INTERVAL:
            self.say("Note: a frame with its dark frame takes longer than "
                     f"{TL.interval_label(int(self.tl.interval))}, so frames will run late.")
        self.btn_tl.setText("Stop time-lapse")
        self._set_enabled(True)
        self.tl.begin()
        self._tl_tick.start()
        self._timelapse_tick()

    def _timelapse_tick(self):
        tl = self.tl
        if tl is None:
            return
        if tl.stopped and not tl.busy:
            self._timelapse_finished()
            return
        total = f" of {tl.count}" if tl.count else ""
        if tl.busy:
            self.tl_status.setText(f"Frame {tl.attempts + 1}{total}: shooting…")
            return
        if tl.stopped:
            return
        w = tl.wait()
        if w > 0:
            m, s = divmod(int(w + 0.999), 60)
            self.tl_status.setText(f"{tl.taken} taken{total} · next in {m}:{s:02d}")
            return
        tl.frame_started()
        self.tl_status.setText(f"Frame {tl.attempts + 1}{total}: shooting…")
        self.session.submit(TL.job_frame, self._tl_exposure, exposure_journal(self.serial),
                            dark=self._tl_dark, on_done=self._timelapse_frame, on_error=self._timelapse_failed,
                            on_progress=lambda p: None)

    def _timelapse_frame(self, r):
        tl = self.tl
        if r.get("battery"):                # refresh the labels (and the keep-awake guard)
            st = {"battery": r["battery"]}
            if r.get("free") is not None:
                st["free"] = r["free"]
            self._show_status(st)
        new = r.get("new")
        if new is None:                     # the pre-frame check said no
            reason = tl.check_camera(r.get("battery") or {}, r.get("free"))
            tl.busy = False
            self.say(f"Time-lapse: stopping, {reason or 'camera not ready'}.")
            tl.stop(reason or "camera not ready")
        else:
            index = tl.attempts
            self.say(f"Time-lapse frame {index + 1}: "
                     f"{', '.join(c.stem for c in new) or 'no new photo found'}")
            darks = r.get("darks") or []
            if darks:
                self.say(f"  dark frame: {', '.join(d.stem for d, _ in darks)}")
            if new and self.chk_autoimport.isChecked():
                meta = {c.key: tl.frame_meta(index) for c in new}
                meta.update({d.key: {"dark_of": key} for d, key in darks})
                self.import_caps(new + [d for d, _ in darks], meta=meta)
            reason = tl.frame_done(len(new), None if new else "no new photo found")
            if reason and reason != "done":
                self.say(f"Time-lapse: stopping, {reason}.")
        self._timelapse_tick()

    def _timelapse_failed(self, msg):
        tl = self.tl
        self.say(f"Time-lapse frame {tl.attempts + 1} failed: {msg}")
        reason = tl.frame_done(0, msg)
        if reason:
            self.say(f"Time-lapse: stopping, {reason}.")
        self._timelapse_tick()

    def _timelapse_finished(self):
        tl, self.tl = self.tl, None
        self._tl_tick.stop()
        self.btn_tl.setText("Start time-lapse")
        self.tl_status.setText(f"Last run: {tl.taken} frame(s), {tl.stopped}.")
        self.say(f"Time-lapse finished: {tl.taken} frame(s) taken ({tl.stopped}).")
        self._set_enabled(self.session.cam is not None)
        self.refresh()

    def _live_frame(self, img):
        self.live_label.setVisible(self.live is not None)    # not for a late frame after Stop
        self.live_label.setPixmap(QPixmap.fromImage(img).scaledToWidth(260, Qt.SmoothTransformation))
        if self.motion is None:
            return
        g = img.convertToFormat(QImage.Format_Grayscale8)
        arr = np.frombuffer(g.constBits(), np.uint8, g.bytesPerLine() * g.height())
        arr = arr.reshape(g.height(), g.bytesPerLine())[:, :g.width()]
        fire = self.motion.feed(arr, time.monotonic())
        self.motion_status.setText(f"Motion: {self.motion.score * 100:.1f}% of the frame changed"
                                   f" · {self.motion_shots} shot(s)")
        if fire and not self.motion_busy:
            self._motion_shoot()

    def arm_motion(self, on):
        if not on:
            self.motion = None
            self.motion_status.setText("")
            return
        if self.live is None:
            self.say("Motion trigger: start the live view first (Wi-Fi).")
            self.chk_motion.setChecked(False)
            return
        self.motion = MOTION.MotionDetector(MOTION.SENSITIVITY[self.motion_sens.currentText()])
        self.motion_shots = 0
        self._motion_snapshot()
        self.say("Motion trigger armed: learning the scene for a moment, then a picture "
                 "whenever something moves.")

    def _motion_snapshot(self):
        """List the camera now, so a trigger can press at once."""
        self.motion_snap = None

        def got(snap):
            self.motion_snap = snap
        self.session.submit(job_snapshot, on_done=got, on_error=lambda m: None)

    def _motion_shoot(self):
        exp = self.exposure()
        plain = not exp.manual and exp.ev == 0 and exp.nd == S.ND_AUTO
        self.motion_busy = True
        self.motion_shots += 1
        n = self.motion_shots
        self.say(f"Motion trigger: something moved, shooting ({n}/{self.motion_max.value()})…")

        def done(new):
            self.motion_busy = False
            self.say(f"Motion shot {n}: {[c.stem for c in new] or 'no new photo found'}")
            if self.motion is not None:
                self._motion_snapshot()
            if new and self.chk_autoimport.isChecked():
                self.import_caps(new, meta={c.key: {"motion": {"index": n}} for c in new})
            if self.motion_shots >= self.motion_max.value():
                self.say("Motion trigger: shot limit reached, disarmed.")
                self.chk_motion.setChecked(False)

        def failed(msg):
            self.motion_busy = False
            self._err(msg)

        self.session.submit(job_shoot, None if plain else exp, exposure_journal(self.serial),
                            self.chk_dark.isChecked(), snapshot=self.motion_snap,
                            on_done=done, on_error=failed, on_progress=self._prog)

    def toggle_live(self):
        if self.live:
            self.chk_motion.setChecked(False)
            self.live.stop()
            self.live = None
            self.session.submit(job_liveview, False)
            self.btn_live.setText("Live view")
            self.live_label.clear()
            self.live_label.setVisible(False)
            return

        def started(_):
            self.live = LiveView(self.host.text().strip())
            self.live.frame.connect(self._live_frame)
            self.live.stopped.connect(lambda e: self.say("Live view stopped. " + e))
            try:
                self.live.start()
                self.btn_live.setText("Stop live view")
            except Exception as e:        # noqa: BLE001
                self._err(f"Could not start ffmpeg: {e}")

        self.session.submit(job_liveview, True, on_done=started, on_error=self._err)

    def build_master_dark(self):
        from extralytro import darkframe
        exp = self.exposure()
        if not exp.manual:
            QMessageBox.information(self, "Master dark", "Set Exposure to Manual first: a "
                                    "master dark is for one shutter time and ISO.")
            return
        count, ok = QInputDialog.getInt(
            self, "Build master dark",
            f"Dark frames to average at {exp.describe()}.\n\nEach takes about a minute "
            "over USB (shoot, then download 17 MB); they're deleted from the camera "
            "once downloaded. 16 gives most of the benefit.",
            16, darkframe.MASTER_MIN, 64)
        if not ok:
            return
        self.say(f"Master dark: {count} dark frames at {exp.describe()}…")

        def done(res):
            path, n, notes = res
            for n_ in notes:
                self.say(f"  {n_}")
            self.say(f"Master dark saved from {n} frames: {path}. Photos at this exposure "
                     "use it from their next decode.")
            self.refresh()

        def failed(msg):
            self._err(msg)
            self.refresh()

        self.session.submit(job_master_dark, exp, count, self.library.calibration_dir,
                            self.serial, exposure_journal(self.serial),
                            on_done=done, on_error=failed, on_progress=self._prog)

    def show_settings(self):
        from .settings_dialog import SettingsDialog
        if self.settings_dialog is None:
            self.settings_dialog = SettingsDialog(refresh=self._read_settings, parent=self)
        self.settings_dialog.show()
        self.settings_dialog.raise_()
        self._read_settings()

    def _read_settings(self):
        dlg = self.settings_dialog

        def done(settings):
            dlg.show_settings(settings)
            self.say(f"Read {len(settings)} camera settings")

        self.session.submit(job_settings, on_done=done, on_error=dlg.show_error)

    def run_on_camera(self, fn, *a, **k):
        """Used by the console tab."""
        return self.session.submit(fn, *a, **k)

    def _show_setup(self, res):
        import time
        before, after, changed, awake = res
        fmt = lambda t: time.strftime("%Y-%m-%d %H:%M", time.localtime(t)) if t else "unknown"  # noqa: E731
        if changed:
            self.lbl["clock"].setText(f"{fmt(after)} (was {fmt(before)})")
            self.say(f"Camera clock set from this PC: {fmt(before)} → {fmt(after)}")
        else:
            self.lbl["clock"].setText(fmt(after) + (" ✓" if after else ""))
        self._awake = bool(awake)
        if awake:
            self.say("Camera idle power-off paused while connected.")
        elif awake is None:
            self.say(f"Battery under {camops.LOW_BATTERY}% and not charging: not keeping the "
                     "camera awake, so it can still switch itself off.")

    def _awake_toggled(self, on):
        self.settings.setValue("camera/keep_awake", on)
        if self.session.cam is not None:
            self._awake = on
            self.session.submit(lambda cam, progress=None: camops.set_idle_timeout(cam, not on),
                                on_done=lambda r: self.say(r), on_error=self.say)

    def shutdown(self):
        if self.live:
            self.live.stop()
        if self._events is not None:
            self._events.blockSignals(True)
        restore = (lambda cam: camops.set_idle_timeout(cam, True)) \
            if self.chk_awake.isChecked() else None     # normal power-saving back
        self.session.shutdown(before_close=restore)
        if self._events is not None:    # last: closing it makes the camera drop the commands too
            self._events.stop()
