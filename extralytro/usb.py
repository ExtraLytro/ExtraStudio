"""USB access to the first-gen Lytro (VID 0x24cf, PID 0x00a1).

Over USB the camera is a mass-storage device that takes vendor SCSI commands.
The command classes match the Wi-Fi protocol (0xC0..0xC6); the CDB carries the
class at byte 0 and the sub-command at byte 2 (per martin-pr/lyli):

    camera info   C2 00 00 …        then content-length + read
    load file     C2 00 01 …  + data-out: path\\0
    content len   C6 00 00 …        data-in 4 bytes (LE)
    read chunk    C4 00 01 00 00 <n> …   data-in 65536, n = chunk index
    exec command  C0 00 FF …  + data-out: text\\0      (unlock hash, shell)   NEEDS-HW
    read uart     C6 00 02 …        data-in                                   NEEDS-HW

Two backends:
  * Windows SCSI pass-through (no driver change; needs the app run as admin to
    open the disk device),
  * libusb via pyusb (Linux/macOS, or Windows after binding WinUSB with Zadig).

STATUS: framing follows lyli's verified download path; the exec/uart CDBs follow
the same class/sub pattern but are not yet verified on hardware.

`LytroUSBClient` exposes the same API as `LytroClient` (info, unlock, shell,
lua, download_file, battery, read_uart), so everything above it is transport-free.
"""
from __future__ import annotations
import logging
import struct
import sys
import threading

from . import safety
from .client import sha1_hex, strip_uart_header, UART_CHUNK_MIN

log = logging.getLogger("extralytro")

VID, PID = 0x24CF, 0x00A1
CHUNK = 65536
DATA_IN, DATA_OUT, NO_DATA = 1, 0, 2


def cdb(cls: int, sub: int, b5: int = 0) -> bytes:
    c = bytearray(12)
    c[0], c[2], c[5] = cls, sub, b5 & 0xFF
    return bytes(c)


# ---- backends -----------------------------------------------------------

def _libusb_backend():
    """Use the libusb DLL bundled by libusb-package when the system has none."""
    try:
        import libusb_package
        return libusb_package.get_libusb1_backend()
    except Exception:                 # noqa: BLE001
        return None


class _PyUSBBackend:
    """Bulk-only transport (31-byte CBW / 13-byte CSW) through libusb."""

    def __init__(self):
        import usb.core
        import usb.util
        self.dev = usb.core.find(idVendor=VID, idProduct=PID, backend=_libusb_backend())
        if self.dev is None:
            raise ConnectionError("no Lytro on USB (libusb)")
        try:
            if self.dev.is_kernel_driver_active(0):
                self.dev.detach_kernel_driver(0)
        except (NotImplementedError, Exception):   # noqa: BLE001 (Windows)
            pass
        self.dev.set_configuration()
        self.tag = 1

    def scsi(self, c: bytes, direction: int, data: bytes = b"", length: int = 0) -> bytes:
        n = len(data) if direction == DATA_OUT else (length if direction == DATA_IN else 0)
        flags = 0x80 if direction == DATA_IN else 0x00
        cbw = struct.pack("<4sIIBBB", b"USBC", self.tag, n, flags, 0, len(c)) + c.ljust(16, b"\x00")
        self.tag += 1
        self.dev.write(0x02, cbw, timeout=10000)
        out = b""
        if direction == DATA_OUT and data:
            self.dev.write(0x02, data, timeout=10000)
        elif direction == DATA_IN and n:
            out = bytes(self.dev.read(0x82, n, timeout=20000))
            if len(out) == 13 and out[:4] == b"USBS":   # short transfer: got CSW
                return b""
        csw = bytes(self.dev.read(0x82, 13, timeout=10000))
        if csw[:4] != b"USBS" or csw[12] != 0:
            log.debug("CSW status %s", csw.hex())
        return out

    def close(self):
        import usb.util
        usb.util.dispose_resources(self.dev)


class _WinSPTDBackend:
    """Windows IOCTL_SCSI_PASS_THROUGH_DIRECT on the camera's disk device."""

    IOCTL = 0x4D014

    def __init__(self, path: str | None = None):
        import ctypes
        from ctypes import wintypes
        self.ct, self.wt = ctypes, wintypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateFileW.restype = wintypes.HANDLE
        self.k = k
        self.h = None
        cands = [path] if path else ([rf"\\.\PhysicalDrive{i}" for i in range(32)]
                                     + [rf"\\.\CdRom{i}" for i in range(8)])
        for p in cands:
            h = k.CreateFileW(p, 0xC0000000, 3, None, 3, 0, None)
            if h in (None, wintypes.HANDLE(-1).value) or h == -1:
                continue
            self.h = h
            try:
                inq = self.scsi(bytes([0x12, 0, 0, 0, 36, 0]), DATA_IN, length=36)
                vendor = inq[8:32].decode("ascii", "replace").lower()
            except OSError:
                vendor = ""
            if "lytro" in vendor:
                self.path = p
                log.info("Lytro USB at %s (%s)", p, vendor.strip())
                return
            k.CloseHandle(h)
            self.h = None
        raise ConnectionError("no Lytro found via SCSI pass-through "
                              "(plug in the camera; run as administrator)")

    def scsi(self, c: bytes, direction: int, data: bytes = b"", length: int = 0) -> bytes:
        ct = self.ct

        class SPTD(ct.Structure):
            _fields_ = [("Length", ct.c_ushort), ("ScsiStatus", ct.c_ubyte),
                        ("PathId", ct.c_ubyte), ("TargetId", ct.c_ubyte),
                        ("Lun", ct.c_ubyte), ("CdbLength", ct.c_ubyte),
                        ("SenseInfoLength", ct.c_ubyte), ("DataIn", ct.c_ubyte),
                        ("DataTransferLength", ct.c_ulong), ("TimeOutValue", ct.c_ulong),
                        ("DataBuffer", ct.c_void_p), ("SenseInfoOffset", ct.c_ulong),
                        ("Cdb", ct.c_ubyte * 16)]

        class WithSense(ct.Structure):
            _fields_ = [("s", SPTD), ("pad", ct.c_ulong), ("sense", ct.c_ubyte * 32)]

        n = len(data) if direction == DATA_OUT else (length if direction == DATA_IN else 0)
        buf = ct.create_string_buffer(data if direction == DATA_OUT else b"", max(n, 1))
        w = WithSense()
        w.s.Length = ct.sizeof(SPTD)
        w.s.CdbLength = len(c)
        w.s.SenseInfoLength = 32
        w.s.DataIn = {DATA_IN: 1, DATA_OUT: 0, NO_DATA: 2}[direction]
        w.s.DataTransferLength = n
        w.s.TimeOutValue = 20
        w.s.DataBuffer = ct.cast(buf, ct.c_void_p)
        w.s.SenseInfoOffset = WithSense.sense.offset
        for i, b in enumerate(c):
            w.s.Cdb[i] = b
        ret = self.wt.DWORD()
        ok = self.k.DeviceIoControl(self.wt.HANDLE(self.h), self.IOCTL,
                                    ct.byref(w), ct.sizeof(w), ct.byref(w), ct.sizeof(w),
                                    ct.byref(ret), None)
        if not ok:
            raise OSError(ct.get_last_error(), "SCSI pass-through failed")
        return buf.raw[:w.s.DataTransferLength] if direction == DATA_IN else b""

    def close(self):
        if self.h:
            self.k.CloseHandle(self.wt.HANDLE(self.h))
            self.h = None


def open_backend():
    errors = []
    if sys.platform == "win32":
        try:
            return _WinSPTDBackend()
        except Exception as e:        # noqa: BLE001
            errors.append(f"pass-through: {e}")
    try:
        return _PyUSBBackend()
    except Exception as e:            # noqa: BLE001
        errors.append(f"libusb: {e}")
    raise ConnectionError("; ".join(errors))


def find_usb_camera() -> bool:
    """Cheap presence check (pyusb if available, else Windows PnP listing)."""
    try:
        import usb.core
        if usb.core.find(idVendor=VID, idProduct=PID, backend=_libusb_backend()) is not None:
            return True
    except Exception:                 # noqa: BLE001
        pass
    if sys.platform == "win32":
        import subprocess
        try:
            out = subprocess.run(
                ["powershell", "-NoProfile", "-Command",
                 "Get-PnpDevice -PresentOnly | Where-Object InstanceId -like '*VID_24CF*PID_00A1*' | Select-Object -First 1 -ExpandProperty InstanceId"],
                capture_output=True, text=True, timeout=8,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
            return "VID_24CF" in out.upper()
        except Exception:             # noqa: BLE001
            return False
    return False


# ---- client -------------------------------------------------------------

class LytroUSBClient:
    """Same public API as LytroClient, over USB."""

    transport = "usb"

    def __init__(self, backend=None, **_ignored):
        self._backend = backend
        self._lock = threading.RLock()
        self._serial = None
        self._unlocked = False

    def connect(self):
        if self._backend is None:
            self._backend = open_backend()
        return self

    def close(self):
        if self._backend:
            self._backend.close()
            self._backend = None

    def __enter__(self):
        return self.connect()

    def __exit__(self, *exc):
        self.close()

    def _scsi(self, *a, **k):
        return self._backend.scsi(*a, **k)

    def _read_stream(self) -> bytes:
        with self._lock:
            cl = self._scsi(cdb(0xC6, 0x00), DATA_IN, length=CHUNK)
            total = struct.unpack("<I", cl[:4])[0] if len(cl) >= 4 else 0
            data, n = b"", 0
            while True:
                chunk = self._scsi(cdb(0xC4, 0x01, n), DATA_IN, length=CHUNK)
                data += chunk
                n += 1
                if len(chunk) < CHUNK or (total and len(data) >= total):
                    break
            return data[:total] if total else data

    def info(self):
        with self._lock:
            self._scsi(cdb(0xC2, 0x00), NO_DATA)
            raw = self._read_stream()

        def field(off):
            end = raw.find(b"\x00", off)
            return raw[off:end if end >= 0 else None].decode("utf-8", "replace")

        d = {"manufacturer": field(0), "serial": field(256),
             "fw_ver": field(384) or field(512), "sw_ver": field(512)}
        self._serial = d["serial"]
        return d

    def unlock(self):
        if self._serial is None:
            self.info()
        self._scsi(cdb(0xC0, 0xFF), DATA_OUT, (sha1_hex(self._serial + " please")).encode() + b"\x00")
        self._unlocked = True
        return True

    def read_uart(self) -> str:
        out = []
        while True:
            raw = self._scsi(cdb(0xC6, 0x02), DATA_IN, length=CHUNK).rstrip(b"\x00")
            out.append(strip_uart_header(raw).decode("latin-1"))
            if len(raw) < UART_CHUNK_MIN:
                break
        return "".join(out)

    def shell(self, cmd: str, *, allow_dangerous=False, read=True) -> str:
        safety.check(cmd, allow_dangerous=allow_dangerous)
        log.info("usb cmd: %s", cmd)
        self._scsi(cdb(0xC0, 0xFF), DATA_OUT, cmd.encode() + b"\x00")
        return self.read_uart() if read else ""

    def lua(self, chunk: str, *, thread=False) -> str:
        return self.shell("rfilua3" if thread else "rfilua3 " + " ".join(chunk.splitlines()))

    def download_file(self, cam_path: str) -> bytes:
        with self._lock:
            self._scsi(cdb(0xC2, 0x01), DATA_OUT, cam_path.encode() + b"\x00")
            return self._read_stream()

    def battery(self) -> bytes:
        return self._scsi(cdb(0xC6, 0x06), DATA_IN, length=0xFF)
