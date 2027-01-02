"""Camera push events (TCP 5677) against a fake event server; no hardware.
Run with: .venv/Scripts/python tests/test_events.py
"""
import os
import socket
import sys
import threading
import time
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtWidgets import QApplication  # noqa: E402

from studio import events  # noqa: E402

APP = QApplication.instance() or QApplication([])


def pump(pred, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        APP.processEvents()
        if pred():
            return True
        time.sleep(0.01)
    return False


class FakeEventServer:
    """Accepts one client at a time and sends what the test queues, framed
    like the camera ("[%s] %s\\r\\n" into a buffer one byte short)."""

    def __init__(self):
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(2)
        self.port = self.srv.getsockname()[1]
        self.clients = []
        self.dropped = 0
        self.joined = threading.Condition()
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            with self.joined:
                self.clients.append(c)
                self.joined.notify_all()

    def _client(self):
        """The current client. The watcher can say "listening" before accept()
        returns here, so wait for the first one that hasn't been dropped."""
        with self.joined:
            assert self.joined.wait_for(lambda: len(self.clients) > self.dropped, 3), \
                "no client connected"
            return self.clients[self.dropped]

    def send(self, raw: bytes):
        self._client().sendall(raw)

    def drop(self):
        self._client().close()
        self.dropped += 1

    def close(self):
        self.srv.close()
        for c in self.clients:
            c.close()


def test_parse_handles_the_cameras_line_endings():
    raw = b"[HeartbeatTick] tick\r\x00[NewPictureAvailable] 12\r[LikedChanged] 7 1\r\n[Zoo"
    evs, tail = events.parse_events(raw)
    assert evs == [("HeartbeatTick", "tick"), ("NewPictureAvailable", "12"),
                   ("LikedChanged", "7 1")]
    assert tail == b"[Zoo"
    evs, tail = events.parse_events(tail + b"m] 3.5\r")
    assert evs == [("Zoom", "3.5")] and tail == b""


def test_new_captures_skips_known_and_already_imported():
    cap = lambda k: SimpleNamespace(key=k)  # noqa: E731
    caps = [cap("a"), cap("b"), cap("c"), cap("d")]
    assert [c.key for c in events.new_captures(caps, {"a", "b"}, {"c"})] == ["d"]


def test_watcher_reports_pictures_and_ignores_heartbeats():
    srv = FakeEventServer()
    w = events.EventWatcher("127.0.0.1", srv.port, retry=(0.1,))
    seen, changed, states = [], [], []
    w.event.connect(lambda n, d: seen.append((n, d)))
    w.picturesChanged.connect(changed.append)
    w.state.connect(states.append)
    w.start()
    try:
        assert pump(lambda: "listening" in states)
        srv.send(b"[HeartbeatTick] tick\r\x00[NewPictureAvailable] 41\r\x00[Zoom] 2.0\r")
        assert pump(lambda: len(seen) == 2)
        assert seen == [("NewPictureAvailable", "41"), ("Zoom", "2.0")]
        assert changed == ["NewPictureAvailable"]
        # the camera drops the link: the watcher says so and reconnects
        srv.drop()
        assert pump(lambda: states.count("listening") == 2), states
        srv.send(b"[PictureDeleted] 41\r")
        assert pump(lambda: changed == ["NewPictureAvailable", "PictureDeleted"])
    finally:
        w.stop()
        srv.close()


def test_watcher_gives_up_quietly_when_nothing_listens():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()                                   # nothing on this port now
    w = events.EventWatcher("127.0.0.1", port, retry=(0.05,))
    states = []
    w.state.connect(states.append)
    w.start()
    try:
        assert pump(lambda: len(states) >= 1, timeout=10)  # Windows takes ~2 s to refuse
        assert all(x.startswith("event port:") for x in states)
    finally:
        w.stop()


def test_watcher_rejects_a_stream_with_no_line_endings():
    srv = FakeEventServer()
    w = events.EventWatcher("127.0.0.1", srv.port, retry=(5,))
    states = []
    w.state.connect(states.append)
    w.start()
    try:
        assert pump(lambda: "listening" in states)
        srv.send(b"x" * 9000)
        assert pump(lambda: any("unexpected data" in x for x in states)), states
    finally:
        w.stop()
        srv.close()


def test_camera_tab_imports_only_pictures_it_has_not_seen():
    import tempfile
    from PySide6.QtCore import QSettings
    from extralytro import camops
    from studio import camera_tab as CT
    from studio.library import Library

    cap = lambda stem: camops.Capture("100PHOTO", stem, {"RAW": 1, "TXT": 1})  # noqa: E731
    listing = [cap("IMG_0001"), cap("IMG_0002")]

    class StubSession:
        worker = SimpleNamespace(cam=object())

        def submit(self, fn, *a, on_done=None, on_error=None, on_progress=None, **k):
            if fn is CT.job_list and on_done:
                on_done(list(listing))

    with tempfile.TemporaryDirectory() as root:
        ini = os.path.join(root, "s.ini")
        tab = CT.CameraTab(Library(root), QSettings(ini, QSettings.IniFormat))
        real, tab.session = tab.session, StubSession()
        imported = []
        tab.import_caps = lambda caps, meta=None: (
            tab._handled.update(c.key for c in caps), imported.append([c.stem for c in caps]))

        tab._pictures_changed()                       # before the first listing: ignored
        assert imported == [] and not tab._listed
        tab._show_list(list(listing))                 # first listing after connecting
        listing.append(cap("IMG_0003"))               # shutter pressed on the camera
        tab._pictures_changed()
        assert imported == [["IMG_0003"]]
        tab._pictures_changed()                       # a second event, nothing new
        assert imported == [["IMG_0003"]]
        tab._handled.add(cap("IMG_0004").key)         # Studio's own shot, already importing
        listing.append(cap("IMG_0004"))
        tab._pictures_changed()
        assert imported == [["IMG_0003"]]
        tab.chk_autoimport.setChecked(False)
        listing.append(cap("IMG_0005"))
        tab._pictures_changed()
        assert imported == [["IMG_0003"]] and len(tab.caps) == 5
        tab.session = real
        tab.shutdown()


def _tab(root):
    from PySide6.QtCore import QSettings
    from studio import camera_tab as CT
    from studio.library import Library
    return CT.CameraTab(Library(root), QSettings(os.path.join(root, "s.ini"), QSettings.IniFormat))


def test_known_thumbnails_are_not_fetched_again():
    import tempfile
    import numpy as np
    from extralytro import camops
    from studio import camera_tab as CT

    def cap(stem, size=1):
        return camops.Capture("100PHOTO", stem, {"RAW": size, "128": 1})
    fetched = []

    class StubSession:
        worker = SimpleNamespace(cam=object())

        def submit(self, fn, *a, on_done=None, **k):
            if fn is CT.job_thumb:
                fetched.append(a[0].stem)
                on_done((a[0], np.zeros((128, 128, 3), np.uint8)))

    with tempfile.TemporaryDirectory() as root:
        tab = _tab(root)
        tab._need_hot_pixels = False
        real, tab.session = tab.session, StubSession()
        tab._show_list([cap("IMG_0001"), cap("IMG_0002")])
        assert fetched == ["IMG_0001", "IMG_0002"]
        tab._show_list([cap("IMG_0001"), cap("IMG_0002"), cap("IMG_0003")])
        assert fetched[2:] == ["IMG_0003"]            # only the new one
        tab._show_list([cap("IMG_0001", 2), cap("IMG_0003")])
        assert fetched[3:] == ["IMG_0001"]            # a reused name is another photo
        assert len(tab._thumbs) == 2                  # IMG_0002 is gone and forgotten
        tab.session = real
        tab.shutdown()


def test_events_close_before_reconnecting_and_after_the_last_command():
    """Closing the event connection makes the camera drop the command connection."""
    import tempfile
    from studio import camera_tab as CT

    log = []

    class Watcher:
        def stop(self):
            log.append("events closed")

        def wait(self):
            log.append("waited")

        def blockSignals(self, on):
            pass

    class Cam:
        def shell(self, cmd, **k):
            log.append(cmd)
            return ""

        def read_uart(self):
            return ""

        def close(self):
            log.append("closed")

    def fail(*a, **k):
        log.append("connect")
        raise OSError("no camera")

    import extralytro
    with tempfile.TemporaryDirectory() as root:
        tab = _tab(root)
        tab._err = lambda msg: log.append("error")
        tab.mode.setCurrentText("Wi-Fi")
        tab._events = Watcher()
        real, pause = extralytro.LytroClient, CT.EVENT_CLOSE_PAUSE
        extralytro.LytroClient, CT.EVENT_CLOSE_PAUSE = fail, 0
        try:
            tab.connect_camera()
            assert pump(lambda: "error" in log)
        finally:
            extralytro.LytroClient, CT.EVENT_CLOSE_PAUSE = real, pause
        assert log == ["events closed", "waited", "connect", "error"] and tab._events is None
        log.clear()
        tab._events, tab.session.worker.cam = Watcher(), Cam()
        tab.chk_awake.setChecked(True)
        tab.shutdown()
        assert log == ["rfiidle 1", "closed", "events closed"], log


def test_closing_mid_import_stops_it_and_the_next_listing_finishes_it():
    import tempfile
    from extralytro import camops
    from extralytro import protocol as P
    from extralytro.client import LytroClient
    from tests.fake_camera import FakeCamera

    srv = FakeCamera(blob=os.urandom(3 * 1024 * 1024))
    srv.start()
    size = len(srv.blob)
    cap = camops.Capture("100PHOTO", "IMG_0001", {"TXT": size, "RAW": size})
    with tempfile.TemporaryDirectory() as root:
        tab = _tab(root)
        cam = LytroClient(host="127.0.0.1", port=srv.port, keepalive=False, timeout=3).connect()
        cam.unlock()
        tab.session.worker.cam = cam
        # one read into the .RAW, with the .TXT saved, the camera waits until Studio closes
        held = len(srv.read_sizes) + size // 0x40000 + 1       # the fake sends 256 KB a read
        handle = srv._handle

        def hold(conn, cclass, csub, *a):
            if cclass == P.CMD_READ and csub == P.READ_READ and len(srv.read_sizes) >= held:
                cam.stopping.wait(10)
            handle(conn, cclass, csub, *a)

        srv._handle = hold
        tab.import_caps([cap])
        assert pump(lambda: len(srv.read_sizes) >= held)
        t = time.monotonic()
        tab.shutdown()
        assert time.monotonic() - t < 5 and tab.session.thread.isFinished()
        d = tab.library.item_dir("Camera", "100PHOTO", "IMG_0001")
        assert not os.path.exists(os.path.join(d, "item.json")), "finished too early to test"

        tab = _tab(root)
        tab._need_hot_pixels = False
        sent = []
        tab.import_caps = lambda caps, meta=None: sent.append([c.stem for c in caps])
        other = camops.Capture("100PHOTO", "IMG_0002", {"RAW": size})
        tab._show_list([cap, other])
        assert sent == [["IMG_0001"]]
        tab._show_list([cap, other])                          # only after connecting
        assert len(sent) == 1
        tab.shutdown()


def test_first_connection_shows_dark_frame_progress_and_clears_it():
    """The status used to say "Fetching the dark frame" for good, as if stuck."""
    import tempfile
    from PySide6.QtCore import QSettings
    from extralytro import camops, hotpixel
    from studio import camera_tab as CT
    from studio.library import Library

    caps = [camops.Capture("100PHOTO", "IMG_0001", {"RAW": 1, "TXT": 1})]
    jobs = []

    class StubSession:
        worker = SimpleNamespace(cam=object())

        def submit(self, fn, *a, **k):
            jobs.append((fn, a, k))

    class Cam:
        def download_file(self, path, progress=None):
            for got in range(0, 1001):
                progress(got, 1000)
            return b"x" * 1000

    with tempfile.TemporaryDirectory() as root:
        ini = os.path.join(root, "s.ini")
        tab = CT.CameraTab(Library(root), QSettings(ini, QSettings.IniFormat))
        real, tab.session = tab.session, StubSession()
        real_map, hotpixel.build_map = hotpixel.build_map, lambda *a: [1, 2, 3]
        try:
            for fails in (False, True):
                jobs.clear()
                tab._need_hot_pixels = True
                tab._show_list(caps)
                assert [j[0] for j in jobs] == [CT.job_thumb, CT.job_hot_pixels]  # thumbnails first
                fn, a, k = jobs[-1]
                got = []
                n = fn(Cam(), *a, progress=lambda p, got=got, k=k: (got.append(p), k["on_progress"](p)))
                floats = [p for p in got if isinstance(p, float)]
                assert floats == [i / 100 for i in range(101)], floats
                assert not tab.progress.isHidden() and "hot pixels" in tab.status.text()
                k["on_error"]("dropped") if fails else k["on_done"](n)
                assert tab.progress.isHidden()
                assert tab.status.text() == "1 photos on camera"
            jobs.clear()
            tab._show_list(caps)                      # later listings don't fetch it again
            assert [j[0] for j in jobs] == [CT.job_thumb]
        finally:
            hotpixel.build_map = real_map
            tab.session = real
            tab.shutdown()


if __name__ == "__main__":
    n = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            n += 1
            print("PASS", name)
    print(f"all {n} event tests passed")
