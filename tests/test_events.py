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
