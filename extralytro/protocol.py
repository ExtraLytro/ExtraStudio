"""Wire protocol for the first-gen Lytro (model F01).

Message framing and command IDs follow the lytro_unlock/lytroctrl reverse
engineering (https://github.com/ea/lytro_unlock). This is a clean reimplementation
with explicit framing so the rest of the client can stay readable.

Frame (little-endian):
    u32 sync   = 0xFAAA55AF
    u32 length          (payload length for a request; expected length for a response)
    u32 flags           (bit0 = no-payload, bit1 = is-response)
    u16 cmd_class        (0xC0..0xC6)
    u8  cmd_sub
    [extra_params bytes]
    [payload bytes]
"""
from __future__ import annotations
import struct

SYNC_HEADER = 0xFAAA55AF

# Command classes
CMD_CTRL = 0xC0
CMD_FW = 0xC1
CMD_LOAD = 0xC2
CMD_CLR = 0xC3
CMD_READ = 0xC4
CMD_FW_UP = 0xC5
CMD_QUERY = 0xC6

# CMD_CTRL (0xC0) sub-commands
CTRL_TAKE_PHOTO = 0x00
CTRL_REBOOT = 0x03
CTRL_SET_TIME = 0x04
CTRL_MANUAL_CTRL = 0x0C
CTRL_WIFI_OFF = 0x0D
CTRL_INJECT_UART = 0xFE
CTRL_EXEC_CMD = 0xFF

# CMD_LOAD (0xC2) sub-commands
LOAD_CAMERA_INFO = 0x00
LOAD_FILE = 0x01
LOAD_PHOTO_LIST = 0x02
LOAD_DIR_LIST = 0x03       # path\0 -> parse_dir_list()
LOAD_PHOTO = 0x05
LOAD_CALIBRATION = 0x06
LOAD_RAW = 0x0A

# CMD_READ (0xC4)
READ_READ = 0x00

# CMD_QUERY (0xC6) sub-commands
QUERY_CONTENT_LENGTH = 0x00
QUERY_READ_UART = 0x02
QUERY_CAMERA_TIME = 0x03
QUERY_BATTERY = 0x06
QUERY_SETTINGS = 0x0A

# MANUAL_CTRL extra_params selector (first byte after the fixed header)
MANUAL_ZOOM = 0x03
MANUAL_ENABLE = 0x06
MANUAL_LIVEVIEW = 0x07

_HEADER = struct.Struct("<IIIHB")  # sync,length,flags,cmd_class,cmd_sub  = 15 bytes


class Message:
    __slots__ = ("cmd_class", "cmd_sub", "length", "flags", "extra_params", "payload")

    def __init__(self, cmd_class, cmd_sub, *, payload=b"", length=None,
                 extra_params=None, is_response=False):
        self.cmd_class = cmd_class
        self.cmd_sub = cmd_sub
        self.payload = payload
        self.extra_params = extra_params
        # flags: bit0 set when there is no payload, bit1 set for responses
        self.flags = (int(is_response) << 1) | int(len(payload) == 0)
        if length is not None:
            self.length = length
        else:
            self.length = len(payload)

    def build(self, base_msg_len: int = 0) -> bytes:
        out = _HEADER.pack(SYNC_HEADER, self.length, self.flags,
                           self.cmd_class, self.cmd_sub)
        if self.extra_params:
            out += self.extra_params
        if base_msg_len and len(out) < base_msg_len:
            out += b"\x00" * (base_msg_len - len(out))
        # a request with a payload carries it after the (padded) header
        if not self.flags & 0x01:
            out += self.payload
        return out

    @classmethod
    def parse_header(cls, data: bytes) -> "Message":
        sync, length, flags, cmd_class, cmd_sub = _HEADER.unpack(data[:15])
        if sync != SYNC_HEADER:
            raise ValueError(f"bad sync 0x{sync:08x}")
        msg = cls(cmd_class, cmd_sub, payload=b"")
        msg.flags = flags
        msg.length = length
        if len(data) > 16:
            msg.extra_params = data[16:]
        return msg

    def __repr__(self):
        return (f"Message(cls=0x{self.cmd_class:02x} sub=0x{self.cmd_sub:02x} "
                f"len={self.length} flags={self.flags} "
                f"payload={len(self.payload)}B)")


# ---- request builders ---------------------------------------------------

def exec_cmd(text: str) -> Message:
    """Send a monitor-shell command string (also used for the unlock hash)."""
    return Message(CMD_CTRL, CTRL_EXEC_CMD, payload=text.encode("utf-8") + b"\x00")


def get_camera_info() -> Message:
    return Message(CMD_LOAD, LOAD_CAMERA_INFO)


def content_length() -> Message:
    return Message(CMD_QUERY, QUERY_CONTENT_LENGTH, length=0x4)


def read_chunk(offset: int = 0, size: int = 0xFFFF) -> Message:
    """Read `size` bytes from `offset` of the file set up by load_file.

    The camera reads a 4-byte little-endian offset from byte 15 of the frame
    (carried here as extra_params). Omitting it — as lytroctrl did — makes every
    read return offset 0, so multi-chunk downloads come back as the first chunk
    repeated. Passing the running offset is what makes downloads advance.
    """
    return Message(CMD_READ, READ_READ, length=size,
                   extra_params=struct.pack("<I", offset))


def read_uart() -> Message:
    return Message(CMD_QUERY, QUERY_READ_UART, length=0xFFFFF)


def load_file(path: str) -> Message:
    return Message(CMD_LOAD, LOAD_FILE, payload=path.encode("utf-8") + b"\x00")


def dir_list(path: str) -> Message:
    return Message(CMD_LOAD, LOAD_DIR_LIST, payload=path.encode("utf-8") + b"\x00")


ATTR_VOLUME, ATTR_DIR = 0x08, 0x10


def parse_dir_list(data: bytes) -> list:
    """LOAD_DIR_LIST reply -> [(name, size, is_folder)], without ".", ".." and the
    volume label. Layout read from the 1.0a208 firmware: u32 1, u32 n, then n x
    (u32 FAT attributes, u32 size, u32 offset of the name), then the names.
    Raises ValueError on a damaged reply, so a short list never passes for whole."""
    if len(data) < 8:
        raise ValueError("the folder list is too short")
    _, n = struct.unpack_from("<II", data, 0)
    if 8 + 12 * n > len(data):
        raise ValueError("the folder list is cut off")
    out = []
    for i in range(n):
        attr, size, off = struct.unpack_from("<III", data, 8 + 12 * i)
        end = data.find(b"\x00", off)
        if off < 8 + 12 * n or end < 0:
            raise ValueError("the folder list is damaged")
        name = data[off:end].decode("utf-8", "replace")
        if name in ("", ".", "..") or attr & ATTR_VOLUME:
            continue
        out.append((name, size, bool(attr & ATTR_DIR)))
    return out


def photo_list() -> Message:
    return Message(CMD_LOAD, LOAD_PHOTO_LIST)


def load_photo(index: int) -> Message:
    return Message(CMD_LOAD, LOAD_PHOTO, extra_params=struct.pack("<I", index))


def load_raw(index: int) -> Message:
    return Message(CMD_LOAD, LOAD_RAW, extra_params=struct.pack("<I", index))


def load_calibration() -> Message:
    return Message(CMD_LOAD, LOAD_CALIBRATION)


def battery() -> Message:
    return Message(CMD_QUERY, QUERY_BATTERY, length=0xFF)


def set_zoom(value: str) -> Message:
    return Message(CMD_CTRL, CTRL_MANUAL_CTRL,
                   payload=str(value).encode("utf-8"),
                   extra_params=bytes([MANUAL_ZOOM]))


def live_view(enable=True, cratio=1, fps=2) -> Message:
    payload = (b"1" if enable else b"0") + f"{cratio}{fps}".encode("utf-8")
    return Message(CMD_CTRL, CTRL_MANUAL_CTRL, payload=payload,
                   extra_params=bytes([MANUAL_LIVEVIEW]))


# ---- native file upload (LOAD 0x01 + bit0, then 0xC5 chunks, then 0xC3) ----
# The flagged open runs mkdir -p on the parent, deletes
# an existing file of that name, creates it and opens it for writing. A create,
# write or delete on C: hits an assert (crash), so callers must keep to I:.

CLR_CLEAR = 0x00


def open_for_write(path: str) -> Message:
    return Message(CMD_LOAD, LOAD_FILE, payload=path.encode("utf-8") + b"\x00",
                   extra_params=b"\x01")


def write_chunk(offset: int, data: bytes) -> Message:
    """0xC5: the u32 file offset sits at frame bytes 14..17 (overlapping the sub byte)."""
    return Message(CMD_FW_UP, offset & 0xFF, payload=data,
                   extra_params=(offset >> 8).to_bytes(3, "little"))


def clear_transfer() -> Message:
    """0xC3: frees the transfer and closes any file opened by LOAD 0x01."""
    return Message(CMD_CLR, CLR_CLEAR)
