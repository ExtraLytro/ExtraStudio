"""Write small files to the camera's I: drive using the on-camera Lua (rfilua3).

The camera protocol has no general upload (only the firmware updater, which we
never touch), but the stock Lua 5.1 has the io library. Each command appends
one hex-encoded chunk and prints the file's new size; we wait for that size
before sending the next chunk, then download the file and compare bytes.

Measured on fw 1.0a208 (2026-12-06):
  - rfilua3 feeds the Lua *console*: commands over ~500 chars are split, which
    leaves the console waiting for the rest of a chunk (">>" prompt) and
    corrupts every later command. MAX_CMD keeps well under that.
  - "]] )" un-sticks the console: closes any open long string, then is a syntax
    error, which makes Lua 5.1's REPL drop its buffer. reset_lua() sends it.
  - Lua long brackets [[...]] are used for every string, so the monitor never
    sees quotes or backslash escapes.
"""
from __future__ import annotations

import re
import time

_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_LOGMSG = re.compile(r"\[\d{8}\.\d{6}\][^\n]*\n?")


def clean(text: str) -> str:
    """Console text without colour codes and interleaved firmware log lines
    (same as ramload.clean; kept here so this module stands alone)."""
    return _LOGMSG.sub("", _ANSI.sub("", text))

MAX_CMD = 400
_ERR = re.compile(r"stdin:\d+:[^\n]*|attempt to [^\n]*|No such file[^\n]*")


def _lua_until(cam, chunk: str, pattern: re.Pattern, tries=25, poll=0.2) -> re.Match:
    cam.read_uart()
    cmd = "rfilua3 " + chunk
    if len(cmd) > MAX_CMD:
        raise ValueError(f"Lua command is {len(cmd)} chars (max {MAX_CMD})")
    text = cam.shell(cmd)
    for _ in range(tries):
        t = clean(text)
        if m := pattern.search(t):
            return m
        if e := _ERR.search(t):
            raise RuntimeError(f"camera Lua error: {e.group(0).strip()}")
        time.sleep(poll)
        text += cam.read_uart()
    raise RuntimeError(f"no answer from Lua; got {clean(text)[-200:]!r}")


def reset_lua(cam):
    """Clear a half-entered chunk out of the Lua console, then check it answers."""
    cam.read_uart()
    cam.shell("rfilua3 ]] ) ")
    time.sleep(0.3)
    _lua_until(cam, "print('XLY_OK',2+2)", re.compile(r"XLY_OK\s+4"))


def mkdir(cam, path: str):
    """Create a directory on I: (monitor `mkdir`); an existing one is fine."""
    if not re.fullmatch(r"I:\\[A-Za-z0-9_\\]+", path):
        raise ValueError(f"refusing odd path {path!r}")
    cam.read_uart()
    cam.shell(f"mkdir {path}")
    time.sleep(0.3)
    cam.read_uart()


def put_file(cam, path: str, data: bytes, *, verify=True, progress=None) -> int:
    """Write data to path on I: (8.3 names). Returns the number of commands sent."""
    if not re.fullmatch(r"I:\\[A-Za-z0-9_\\]{1,60}\.[A-Za-z0-9]{1,3}", path):
        raise ValueError(f"refusing odd path {path!r} (use I:\\DIR\\NAME.EXT)")
    reset_lua(cam)
    # One handle, kept in a Lua global across rfilua3 commands (they share one
    # Lua state): open "wb" once, write each chunk, close. Not append mode: an
    # "ab" open failed on the camera (DirectFsFileOpen uiStatus 0x6) while an
    # earlier handle to the file was still open. Not f:seek() either: the fseek
    # shim returns the new position, which Lua reads as failure (nil, "No error").
    # Content and size are checked by reading the file back.
    m = _lua_until(cam, f"collectgarbage() XLYF=io.open([[{path}]],[[wb]]) "
                        f"print('XLY_OPEN',XLYF and 1 or 0)", re.compile(r"XLY_OPEN\s+(\d)"))
    if m.group(1) != "1":
        raise RuntimeError(f"{path}: could not open for writing")
    template = ("local ok=XLYF:write((([[{h}]]):gsub([[..]],function(x) return "
                "string.char(tonumber(x,16)) end))) print('XLY_PUT',ok and 1 or 0,{n})")
    overhead = len("rfilua3 " + template.format(h="", n=999999))
    per = max(1, (MAX_CMD - overhead) // 2)
    sent, off = 1, 0
    try:
        while off < len(data):
            chunk = data[off:off + per]
            want = off + len(chunk)
            m = _lua_until(cam, template.format(h=chunk.hex().upper(), n=want),
                           re.compile(rf"XLY_PUT\s+(\d)\s+{want}\b"))
            if m.group(1) != "1":
                raise RuntimeError(f"{path}: f:write failed on the chunk ending at {want}")
            off, sent = want, sent + 1
            if progress:
                progress(off, len(data))
    finally:
        _lua_until(cam, "if XLYF then XLYF:close() XLYF=nil end print('XLY_CLOSED')",
                   re.compile(r"XLY_CLOSED"))
        sent += 1
    if verify:
        back = cam.download_file(path)
        if back != data:
            raise RuntimeError(f"{path}: read back {len(back)} bytes that differ from the {len(data)} written")
    return sent


_NATIVE_PATH = re.compile(r"I:\\[A-Za-z0-9_\\]{1,60}\.[A-Za-z0-9]{1,3}")


def close_transfer(cam) -> None:
    """Close the file the last download or upload left open (0xC3). Until then the
    camera refuses to delete it. Wi-Fi only; does nothing over USB."""
    from . import protocol as P
    if hasattr(cam, "_send") and hasattr(cam, "_recv"):
        with cam._lock:
            cam._send(P.clear_transfer())
            cam._recv()


def put_file_native(cam, path: str, data: bytes, *, chunk=0x8000, verify=True,
                    progress=None) -> int:
    """Upload over the wire protocol, no Lua: LOAD 0x01 (+bit0) opens for write,
    0xC5 chunks write at an offset, 0xC3 closes. Returns the number of chunks.

    Verified over Wi-Fi 2027-01-01 (fw 1.0a208): 77 KB in 1.8 s, read back identical.
    Each write answers with length 1, not the byte count, so a short write only
    shows up in the read-back: keep verify on. Only I:\\ paths: create/write on C:
    asserts and reboots the camera. The open replaces an existing file of that name.
    """
    from . import protocol as P
    if not _NATIVE_PATH.fullmatch(path):
        raise ValueError(f"refusing path {path!r} (use I:\\DIR\\NAME.EXT)")
    n = 0
    with cam._lock:
        cam._send(P.open_for_write(path))
        if cam._recv().length == 0:          # length 0 = the handler failed
            raise RuntimeError(f"{path}: camera refused the open for write")
        try:
            for off in range(0, len(data), chunk):
                part = data[off:off + chunk]
                cam._send(P.write_chunk(off, part))
                r = cam._recv()
                if r.length == 0:            # as for the open: the handler failed
                    raise RuntimeError(f"{path}: camera refused the write at {off}")
                n += 1
                if progress:
                    progress(off + len(part), len(data))
        finally:
            close_transfer(cam)
    if verify:
        try:
            back = cam.download_file(path)
        finally:
            close_transfer(cam)
        if back != data:
            raise RuntimeError(f"{path}: read back {len(back)} bytes that differ from the {len(data)} written")
    return n


# --- cleanup ---------------------------------------------------------------
# Lua here has no os library, so the only delete is the monitor's `del`, which
# safety.py blocks in general. These wrappers unblock it for exactly one case:
# our own scratch folder, after a `dir` listing shows the target is what we
# expect (a file, or an empty folder), then a second listing confirms it went.
SCRATCH = "I:\\XLYTRO"
_ENTRY = re.compile(r"^(\S+)\s+\(-\)\s+(<DIR>|\d+)\s*$", re.M)


def list_dir(cam, path: str = SCRATCH) -> dict[str, int | None] | None:
    """Entries of a directory: name -> size (None for a subdirectory).
    Returns None if the directory doesn't exist. '.' and '..' are left out."""
    if not re.fullmatch(r"I:\\[A-Za-z0-9_\\]+", path):
        raise ValueError(f"refusing odd path {path!r}")
    cam.read_uart()
    text = cam.shell(f"dir {path}")
    time.sleep(0.3)
    text = clean(text + cam.read_uart())
    # A missing dir prints "Can't change to ..." and then lists the *current*
    # directory, so the listing must not be trusted in that case.
    if "Can't change" in text:
        return None
    out = {}
    for name, size in _ENTRY.findall(text):
        if name not in (".", ".."):
            out[name.upper()] = None if size == "<DIR>" else int(size)
    return out


def _scratch_name(path: str) -> str:
    m = re.fullmatch(r"I:\\XLYTRO\\([A-Za-z0-9_]{1,8}\.[A-Za-z0-9]{1,3})", path, re.I)
    if not m:
        raise ValueError(f"refusing to delete {path!r}: only files directly in {SCRATCH}")
    return m.group(1).upper()


def delete_file(cam, path: str) -> bool:
    """Delete one of our files in I:\\XLYTRO. Returns False if it wasn't there."""
    name = _scratch_name(path)
    before = list_dir(cam)
    if before is None or name not in before:
        return False
    if before[name] is None:
        raise RuntimeError(f"{path} is a directory, not deleting")
    close_transfer(cam)                      # a file still open from a download can't be deleted
    out = clean(cam.shell(f"del {path}", allow_dangerous=True))
    time.sleep(0.3)
    out += clean(cam.read_uart())
    after = list_dir(cam)
    if after is None or name in after:
        raise RuntimeError(f"del {path} didn't remove it: {out.strip()[-200:]!r}")
    return True


def remove_scratch_dir(cam) -> bool:
    """Remove I:\\XLYTRO if (and only if) it is empty. False if it wasn't there."""
    entries = list_dir(cam)
    if entries is None:
        return False
    if entries:
        raise RuntimeError(f"{SCRATCH} is not empty: {sorted(entries)}")
    out = clean(cam.shell(f"del {SCRATCH}", allow_dangerous=True))
    time.sleep(0.3)
    out += clean(cam.read_uart())
    if list_dir(cam) is not None:
        raise RuntimeError(f"del {SCRATCH} didn't remove it: {out.strip()[-200:]!r}")
    return True


def clean_scratch(cam, *, remove_dir=True) -> list[str]:
    """Delete every plain file in I:\\XLYTRO (then the folder). Returns what went."""
    entries = list_dir(cam)
    if entries is None:
        return []
    if any(size is None for size in entries.values()):
        raise RuntimeError(f"{SCRATCH} has subdirectories, not touching it: {entries}")
    gone = []
    for name in sorted(entries):
        path = f"{SCRATCH}\\{name}"
        if delete_file(cam, path):
            gone.append(path)
    if remove_dir and remove_scratch_dir(cam):
        gone.append(SCRATCH)
    return gone
