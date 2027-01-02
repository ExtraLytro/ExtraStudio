"""Push events from the camera (TCP 5677, Wi-Fi only).

The camera sends one text line per event, "[Name] detail\\r", and
"[HeartbeatTick] tick" whenever it has been idle for 100 ms. Studio uses
NewPictureAvailable to pick up pictures taken with the camera's own shutter
button. Confirmed on a camera (fw 1.0a208, 2027-01-01): the event comes 2-3 s after the
shutter press, next to an open command link. The watcher stays quiet if it can't
connect, and the rest of Studio doesn't depend on it.

Closing the event connection makes the camera drop the command connection too,
within 0.2 s (3 of 3 tries, 2027-01-01). So stop a watcher before opening a command
connection, or after the last command, never in between.
"""

import socket
import threading

from PySide6.QtCore import QObject, Signal

EVENT_PORT = 5677
NEW_PICTURE = "NewPictureAvailable"
DELETED = ("PictureDeleted", "AllPicturesDeleted")


def parse_events(buf: bytes):
    """Split a byte stream into (name, detail) events; returns them and the
    unconsumed tail. Lines end in \\r, \\n or NUL (the camera's buffer is one
    byte short, so "\\r\\n" may arrive as "\\r\\0" or just "\\r")."""
    out = []
    buf = buf.replace(b"\x00", b"\n").replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    *lines, rest = buf.split(b"\n")
    for ln in lines:
        s = ln.decode("latin-1").strip()
        if s.startswith("[") and "]" in s:
            name, _, detail = s[1:].partition("]")
            out.append((name, detail.strip()))
    return out, rest


def new_captures(caps, known, handled=()):
    """Captures in a fresh listing that weren't listed before and aren't
    already being imported."""
    return [c for c in caps if c.key not in known and c.key not in handled]


class EventWatcher(QObject):
    """Reads the event socket on a thread; reconnects with a growing pause.
    Signals are delivered on the GUI thread (queued connections)."""

    event = Signal(str, str)        # every event except heartbeats
    picturesChanged = Signal(str)   # a picture was added or deleted (event name)
    state = Signal(str)             # "listening", or why it stopped listening

    def __init__(self, host, port=EVENT_PORT, retry=(2, 5, 15, 30)):
        super().__init__()
        self.host, self.port, self.retry = host, port, retry
        self._stop = threading.Event()
        self._sock = None
        self._thread = None

    def start(self):
        self._thread = threading.Thread(target=self._run, daemon=True, name="camera-events")
        self._thread.start()

    def stop(self):
        self._stop.set()
        s = self._sock
        if s is not None:
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def wait(self, timeout=6):
        """After stop(): wait until the event connection is really closed."""
        if self._thread is not None:
            self._thread.join(timeout)

    def _run(self):
        fails = 0
        while not self._stop.is_set():
            try:
                self._listen()
                fails = 0
                why = "the camera closed the event connection"
            except OSError as e:
                fails += 1
                why = f"event port: {e}"
            if self._stop.is_set():
                break
            self.state.emit(why)
            self._stop.wait(self.retry[min(fails, len(self.retry) - 1)])

    def _listen(self):
        with socket.create_connection((self.host, self.port), timeout=5) as s:
            self._sock = s
            s.settimeout(10)        # the camera sends a heartbeat every 100 ms when idle
            self.state.emit("listening")
            tail = b""
            try:
                while not self._stop.is_set():
                    chunk = s.recv(4096)
                    if not chunk:
                        return
                    events, tail = parse_events(tail + chunk)
                    if len(tail) > 4096:            # no line ending in sight: not our protocol
                        raise OSError("unexpected data on the event port")
                    for name, detail in events:
                        if name == "HeartbeatTick":
                            continue
                        self.event.emit(name, detail)
                        if name == NEW_PICTURE or name in DELETED:
                            self.picturesChanged.emit(name)
            finally:
                self._sock = None

