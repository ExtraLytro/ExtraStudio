"""High-level client for the first-gen Lytro (model F01).

    from extralytro.client import LytroClient
    with LytroClient() as cam:
        cam.unlock()
        print(cam.info())
        print(cam.shell("ver"))
        print(cam.lua('print(_VERSION)'))

Everything is logged to extralytro.log by default. A background keep-alive
thread (correctly sending a query, unlike the original lytroctrl) stops the
camera's watchdog from turning Wi-Fi off. All socket access is serialised with a
lock so the keep-alive and the main thread cannot interleave frames.
"""
from __future__ import annotations
import hashlib
import logging
import socket
import struct
import threading
import time

from . import protocol as P
from . import safety

DEFAULT_HOST = "10.100.1.1"
DEFAULT_PORT = 5678
BASE_MSG_LEN = 28          # TCP framing pad used by the camera
UART_CHUNK_MIN = 450       # SyncUart keeps reading while chunks are >= this

# Bytes asked for per Read. Measured on the F01 (fw 1.0a208, Wi-Fi, one 16 MB
# RAW, all byte-identical): 64 KB 0.50 MB/s, 256 KB 1.14, 1 MB 1.49, 4 MB 1.65.
# A single 16 MB read hung the camera's network side until a power cycle, so
# reads are capped well below that. If a big read comes back empty or times out
# the client drops to the 64 KB lytroctrl size for the rest of the connection.
READ_CHUNK_SAFE = 0xFFFF
READ_CHUNK_FAST = 0x100000  # 1 MiB: 3x the 64 KB speed, plenty of margin
READ_CHUNK_MAX = 0x400000   # 4 MiB: biggest size verified; never ask for more

log = logging.getLogger("extralytro")


UART_HEADER = b"\x01\x00\x00\x00"


def strip_uart_header(payload: bytes) -> bytes:
    """Drop the 8-byte header the camera puts at the start of each UART chunk."""
    return payload[8:] if payload[:4] == UART_HEADER else payload


def sha1_hex(msg: str) -> str:
    return hashlib.sha1(msg.encode("utf-8")).hexdigest()


class DownloadStopped(BaseException):
    """A download was cut short on purpose (`stopping` was set, e.g. the app is closing).
    Not an Exception, so nothing that retries failed downloads starts it again."""


def stoppable(stopping, progress=None):
    """A progress callback that ends the download between two reads once `stopping` is
    set. The link stays usable: every read has had its answer by then."""
    def tick(got, total):
        if progress:
            progress(got, total)
        if stopping.is_set() and got < total:
            raise DownloadStopped
    return tick


class LytroClient:
    def __init__(self, host=DEFAULT_HOST, port=DEFAULT_PORT, timeout=10.0,
                 keepalive=True, logfile="extralytro.log", verbose=False,
                 read_chunk=READ_CHUNK_FAST):
        self.host = host
        self.port = port
        self.timeout = timeout
        self._want_keepalive = keepalive
        self._sock = None
        self._lock = threading.RLock()
        self._ka_thread = None
        self._ka_stop = threading.Event()
        self.stopping = threading.Event()          # set: no new downloads, end the current one
        self._serial = None
        self._unlocked = False
        self.read_chunk = read_chunk               # lowered to SAFE on failure
        self._setup_logging(logfile, verbose)

    # -- logging ---------------------------------------------------------
    def _setup_logging(self, logfile, verbose):
        if not log.handlers:
            log.setLevel(logging.DEBUG)
            fh = logging.FileHandler(logfile, encoding="utf-8")
            fh.setFormatter(logging.Formatter(
                "%(asctime)s %(levelname)s %(message)s"))
            log.addHandler(fh)
            sh = logging.StreamHandler()
            sh.setLevel(logging.DEBUG if verbose else logging.INFO)
            sh.setFormatter(logging.Formatter("%(message)s"))
            log.addHandler(sh)

    # -- connection ------------------------------------------------------
    def connect(self):
        log.info("connecting to %s:%d", self.host, self.port)
        self._sock = socket.create_connection((self.host, self.port), self.timeout)
        return self

    def close(self):
        self._stop_keepalive()
        if self._sock:
            try:
                self._sock.close()
            finally:
                self._sock = None

    def __enter__(self):
        return self.connect()

    def __exit__(self, *exc):
        self.close()

    # -- raw send/recv (lock-guarded) ------------------------------------
    def _send(self, msg: P.Message):
        data = msg.build(base_msg_len=BASE_MSG_LEN)
        log.debug(">>> %r raw=%s", msg, data[:28].hex())
        self._sock.sendall(data[:BASE_MSG_LEN])
        if len(data) > BASE_MSG_LEN:
            self._sock.sendall(data[BASE_MSG_LEN:])

    def _recv(self) -> P.Message:
        data = b""
        while len(data) < BASE_MSG_LEN:
            chunk = self._sock.recv(BASE_MSG_LEN - len(data))
            if not chunk:
                raise ConnectionError("camera closed the connection")
            data += chunk
        msg = P.Message.parse_header(data)
        payload = bytearray(msg.length)
        view, got = memoryview(payload), 0
        while got < msg.length:
            n = self._sock.recv_into(view[got:], msg.length - got)
            if not n:
                break
            got += n
        msg.payload = bytes(view[:got])
        log.debug("<<< %r", msg)
        return msg

    def _transact(self, msg: P.Message) -> P.Message:
        with self._lock:
            self._send(msg)
            return self._recv()

    # -- content read (ContentLength + repeated Read) --------------------
    def _read_stream(self, progress=None) -> bytes:
        """progress: optional progress(bytes so far, total bytes)."""
        with self._lock:
            self._send(P.content_length())
            cl = self._recv()
            total = struct.unpack("<I", cl.payload[:4])[0]
            data = bytearray()
            t0 = time.monotonic()
            while len(data) < total:
                size = min(self.read_chunk, READ_CHUNK_MAX, total - len(data))
                self._send(P.read_chunk(len(data), size))   # offset = bytes so far
                try:
                    m = self._recv()
                except socket.timeout:
                    if size > READ_CHUNK_SAFE:
                        # the link may now be out of step; reconnect to retry,
                        # and this client will use the safe size from now on
                        self._fall_back_to_safe_chunk(size, "timed out")
                    raise
                if not m.payload:
                    if size > READ_CHUNK_SAFE:
                        self._fall_back_to_safe_chunk(size, "returned no data")
                        continue                     # same offset, smaller read
                    break
                data += m.payload
                if progress:
                    progress(min(len(data), total), total)
            if total >= 1 << 20:
                dt = max(time.monotonic() - t0, 1e-6)
                log.info("read %d bytes in %.1f s (%.2f MB/s, chunk %d)",
                         total, dt, total / dt / 1e6, self.read_chunk)
            return bytes(data[:total])

    def _fall_back_to_safe_chunk(self, size, why):
        log.warning("camera %s for a %d-byte read; using %d-byte reads",
                    why, size, READ_CHUNK_SAFE)
        self.read_chunk = READ_CHUNK_SAFE

    # -- high-level ------------------------------------------------------
    def info(self):
        """Return dict with manufacturer, serial, fw_ver, sw_ver."""
        with self._lock:
            self._send(P.get_camera_info())
            self._recv()
            raw = self._read_stream()

        def field(off):
            end = raw.index(b"\x00", off)
            return raw[off:end].decode("utf-8", "replace")

        d = {
            "manufacturer": field(0),
            "serial": field(256),
            "fw_ver": field(384),
            "sw_ver": field(512),
        }
        self._serial = d["serial"]
        return d

    def unlock(self):
        if self._serial is None:
            self.info()
        secret = sha1_hex(self._serial + " please")
        log.info("unlocking (serial=%s)", self._serial)
        self._transact(P.exec_cmd(secret))
        self._unlocked = True
        if self._want_keepalive:
            self._start_keepalive()
        return True

    def read_uart(self) -> str:
        """Drain the monitor/UART output buffer.

        Each READ_UART payload starts with an 8-byte binary header (u32 = 1, then
        4 more bytes) — verified on fw 1.0a208. lytroctrl kept it in the text,
        which splits words wherever a chunk boundary lands (e.g. 'IMG_0' +
        header + '008.JPG'); strip it from every chunk.
        """
        out = []
        while True:
            m = self._transact(P.read_uart())
            raw = m.payload
            out.append(strip_uart_header(raw).decode("latin-1"))
            if len(raw) < UART_CHUNK_MIN:
                break
        return "".join(out)

    def shell(self, cmd: str, *, allow_dangerous=False, read=True) -> str:
        """Run a monitor-shell command. Blocks destructive commands by default."""
        kind = safety.check(cmd, allow_dangerous=allow_dangerous)
        if kind == "risky":
            log.warning("RISKY command: %s", cmd)
        else:
            log.info("cmd: %s", cmd)
        self._transact(P.exec_cmd(cmd))
        if read:
            return self.read_uart()
        return ""

    def lua(self, chunk: str, *, thread=False) -> str:
        """Run an inline Lua chunk via rfilua3 (verified present: Lua 5.1.4).

        rfilua3 <chunk> runs the chunk in the lua thread; empty starts the thread.
        """
        if thread:
            return self.shell("rfilua3")
        # keep it to a single line; the monitor splits on the first space
        one_line = " ".join(chunk.splitlines())
        return self.shell("rfilua3 " + one_line)

    def download_file(self, cam_path: str, retries=1, progress=None) -> bytes:
        """Read a file off the camera (e.g. 'I:\\DCIM\\...' or a Lua script).

        Seen twice right after shooting over Wi-Fi: a read timed out, then the
        camera closed the connection; a fresh connection then read the file
        fine. So a dropped download reconnects and starts the file again
        (reads change nothing on the camera)."""
        log.info("download %s", cam_path)
        with self._lock:
            for attempt in range(retries + 1):
                if self.stopping.is_set():
                    raise DownloadStopped
                try:
                    self._send(P.load_file(cam_path))
                    self._recv()
                    return self._read_stream(stoppable(self.stopping, progress))
                except (socket.timeout, ConnectionError, OSError) as e:
                    if attempt >= retries:
                        raise
                    log.warning("download of %s dropped (%s); reconnecting to retry", cam_path, e)
                    self._reconnect()

    def dir_list(self, cam_path: str) -> list:
        """[(name, size, is_folder)] of a camera folder, from the camera's own list
        (exact names, unlike the console's `dir`). Raises if it can't be read."""
        with self._lock:
            for attempt in range(2):                # like download_file
                try:
                    self._send(P.dir_list(cam_path))
                    self._recv()
                    data = self._read_stream()
                    break
                except (socket.timeout, ConnectionError, OSError) as e:
                    if attempt:
                        raise
                    log.warning("listing %s dropped (%s); reconnecting to retry", cam_path, e)
                    self._reconnect()
        if not data:
            raise IOError(f"the camera could not open {cam_path}")
        return P.parse_dir_list(data)

    def _reconnect(self):
        """A new connection in place of a broken one (unlocked again if it was).
        Holds the lock, so the keep-alive waits instead of using the old socket."""
        with self._lock:
            if self._sock:
                try:
                    self._sock.close()
                except OSError:
                    pass
                self._sock = None
            time.sleep(1.0)
            self._sock = socket.create_connection((self.host, self.port), self.timeout)
            if self._unlocked:
                if self._serial is None:
                    self.info()
                self._transact(P.exec_cmd(sha1_hex(self._serial + " please")))
            log.info("reconnected to %s:%d", self.host, self.port)

    def battery(self) -> bytes:
        return self._transact(P.battery()).payload

    # -- keep-alive ------------------------------------------------------
    def _keepalive_loop(self):
        while not self._ka_stop.wait(25):
            try:
                self._transact(P.get_camera_info())   # actually sent (unlike lytroctrl)
                log.debug("keepalive ping")
            except Exception as e:                    # pragma: no cover
                log.warning("keepalive failed: %s", e)
                return

    def _start_keepalive(self):
        if self._ka_thread and self._ka_thread.is_alive():
            return
        self._ka_stop.clear()
        self._ka_thread = threading.Thread(target=self._keepalive_loop,
                                           name="keepalive", daemon=True)
        self._ka_thread.start()

    def _stop_keepalive(self):
        self._ka_stop.set()
        if self._ka_thread:
            self._ka_thread.join(timeout=2)
