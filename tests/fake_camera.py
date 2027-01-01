"""A minimal fake camera that speaks just enough of the protocol to test the
client offline (no hardware needed). It is intentionally simplistic: it validates
framing, answers GetCameraInfo / ContentLength / Read, accepts EXEC_CMD, and
returns canned UART text for a couple of commands.
"""
import socket
import struct
import threading

from extralytro import protocol as P

BASE = 28
SERIAL = "B5000000000"  # fake serial


def dir_reply(files, folder, unlistable=()):
    """The LOAD_DIR_LIST reply for `folder`, given {camera path: bytes}; b"" when
    there is no such folder. Starts with the label and dot entries of a FAT disk."""
    base = folder.rstrip("\\") + "\\"
    here = {}
    for p, data in files.items():
        if p.startswith(base):
            name, _, rest = p[len(base):].partition("\\")
            here[name] = (0x10, 0) if rest else (0x20, len(data))
    if folder in unlistable or (not here and len(folder) > 3):
        return b""
    items = [("LYTRO", 0x08, 0), (".", 0x10, 0), ("..", 0x10, 0)]
    items += [(n, a, s) for n, (a, s) in here.items()]
    recs, pool = b"", b""
    for n, a, s in items:
        recs += struct.pack("<III", a, s, 8 + 12 * len(items) + len(pool))
        pool += n.encode() + b"\0"
    return struct.pack("<II", 1, len(items)) + recs + pool


def _resp(cmd_class, cmd_sub, payload=b""):
    m = P.Message(cmd_class, cmd_sub, payload=payload, is_response=True)
    # response frames carry payload after the padded header, length = payload len
    m.length = len(payload)
    m.flags = 0x02  # response, has payload
    return m.build(base_msg_len=BASE)


class FakeCamera(threading.Thread):
    def __init__(self, host="127.0.0.1", port=0, max_read=None, blob=None, drop_after=None, files=None):
        """max_read: biggest Read the fake honours; bigger ones get an empty
        reply (a guess at how the real camera might refuse). blob: bytes served
        by LOAD_CAMERA_INFO (and any file load) instead of the info block, to test
        big downloads. drop_after: close the connection once, without replying,
        at that Read (like the camera right after shooting over Wi-Fi); the fake
        then takes a new connection."""
        super().__init__(daemon=True)
        self.max_read = max_read
        self.blob = blob
        self.files = files or {}         # {camera path: bytes}, for listings and loads
        self.read_sizes = []
        self.drop_after = drop_after
        self.connections = 0
        self.srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind((host, port))
        self.srv.listen(1)
        self.port = self.srv.getsockname()[1]
        self._pending_stream = None
        self._stream_off = 0
        self.last_exec = None
        self.unlocked = False

    def _info_blob(self):
        blob = bytearray(640)
        blob[0:5] = b"Lytro"
        s = SERIAL.encode()
        blob[256:256 + len(s)] = s
        fw = b"1.0a208"
        blob[384:384 + len(fw)] = fw
        sw = b"1.2.2"
        blob[512:512 + len(sw)] = sw
        return bytes(blob)

    def run(self):
        while True:
            conn, _ = self.srv.accept()
            self.connections += 1
            with conn:
                if not self._serve(conn):
                    return

    def _serve(self, conn):
        """False when the client closed; True after a deliberate drop."""
        while True:
            hdr = self._recvn(conn, BASE)
            if not hdr:
                return False
            sync, length, flags, cclass, csub = struct.unpack("<IIIHB", hdr[:15])
            hdr_extra = hdr[15:]
            # read trailing payload for requests that carry one
            payload = b""
            if not flags & 0x01:
                payload = self._recvn(conn, length) or b""
            if (cclass == P.CMD_READ and csub == P.READ_READ and self.drop_after is not None
                    and len(self.read_sizes) + 1 == self.drop_after):
                self.read_sizes.append(length)
                self.drop_after = None
                return True
            self._handle(conn, cclass, csub, length, payload, hdr_extra)

    def _handle(self, conn, cclass, csub, length, payload, hdr_extra=b""):
        if cclass == P.CMD_LOAD and (csub == P.LOAD_CAMERA_INFO or self.blob is not None):
            self._pending_stream = self.blob if self.blob is not None else self._info_blob()
            self._stream_off = 0
            conn.sendall(_resp(cclass, csub))
        elif cclass == P.CMD_LOAD and csub in (P.LOAD_DIR_LIST, P.LOAD_FILE) and self.files:
            path = payload.split(b"\x00", 1)[0].decode()
            self._pending_stream = (dir_reply(self.files, path) if csub == P.LOAD_DIR_LIST
                                    else self.files.get(path, b""))
            conn.sendall(_resp(cclass, csub))
        elif cclass == P.CMD_QUERY and csub == P.QUERY_CONTENT_LENGTH:
            total = len(self._pending_stream or b"")
            conn.sendall(_resp(cclass, csub, struct.pack("<I", total)))
        elif cclass == P.CMD_READ and csub == P.READ_READ:
            data = self._pending_stream or b""
            off = struct.unpack("<I", hdr_extra[:4])[0] if len(hdr_extra) >= 4 else 0
            self.read_sizes.append(length)
            if self.max_read is not None and length > self.max_read:
                chunk = b""
            else:
                chunk = data[off:off + min(length, 0x40000)]   # may send less than asked
            conn.sendall(_resp(cclass, csub, chunk))
        elif cclass == P.CMD_CTRL and csub == P.CTRL_EXEC_CMD:
            text = payload.split(b"\x00", 1)[0].decode("utf-8", "replace")
            self.last_exec = text
            if len(text) == 40 and all(c in "0123456789abcdef" for c in text):
                self.unlocked = True  # looks like the unlock hash
            conn.sendall(_resp(cclass, csub))
        elif cclass == P.CMD_QUERY and csub == P.QUERY_READ_UART:
            text = self._uart_for(self.last_exec)
            conn.sendall(_resp(cclass, csub, text.encode("latin-1")))
        else:
            conn.sendall(_resp(cclass, csub))

    def _uart_for(self, cmd):
        if cmd == "ver":
            return "Firmware 1.0a208 (v1.2.2) model F01\n"
        if cmd and cmd.startswith("rfilua3"):
            if "_VERSION" in cmd:
                return "Lua 5.1\n"
            return "ok\n"
        return ""  # short -> client stops reading

    @staticmethod
    def _recvn(conn, n):
        data = b""
        while len(data) < n:
            chunk = conn.recv(n - len(data))
            if not chunk:
                return data or None
            data += chunk
        return data
