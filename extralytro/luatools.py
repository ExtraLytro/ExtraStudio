"""Pack, lint and deploy ExtraLytro's on-camera Lua tools (extralytro/lua/tools/*.lua).

A packed tool is one self-contained file: a header, an XLY_CONFIG table with
the caller's settings, the shared library extralytro/lua/lib/xly.lua wrapped as a
function, then the tool body. Nothing depends on the camera's require path.

lint() is the guard for code that runs on the camera. Inside Lua,
rfi.monitor(cmd) runs ANY console command with no safety.py check, so packed
code may only pass it a string literal from MONITOR_ALLOWED. It also rejects
the bindings that write calibration (rfi.lens.offset) or turn on calibration
captures.
"""
from __future__ import annotations

import os
import re

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "lua")
LIB = os.path.join(ROOT, "lib", "xly.lua")
TOOLS = os.path.join(ROOT, "tools")
CAMERA_DIR = "i:/lua"                    # the firmware's user script folder

# rfiusb 0/1 switch between the viewfinder and the "USB connected" screen (no USB
# stack change; verified in ExtraStudio): over USB the lens is unpowered and the
# shutter ignored unless the viewfinder is up.
MONITOR_ALLOWED = {"rficapture", "rfiusb 0", "rfiusb 1"}

_FORBIDDEN = [
    (re.compile(r"rfi\s*\.\s*lens\s*\.\s*offset\s*\("), "rfi.lens.offset writes the lens calibration"),
    (re.compile(r"""flag\s*\(\s*["']calibration["']\s*,\s*true"""), "calibration captures"),
    (re.compile(r"rfi\s*\.\s*capture\s*\.\s*calibration\s*\(\s*true"), "calibration captures"),
    (re.compile(r"rfi\s*\.\s*settings\s*\."), "settings writes go through Studio's checked setters"),
    (re.compile(r"\bos\s*\.\s*(remove|rename|execute)"), "file deletes/renames"),
]
_MONITOR_CALL = re.compile(r"rfi\s*\.\s*monitor\s*\(\s*(.*?)\s*\)", re.S)
_NAME = re.compile(r"[a-z][a-z0-9_]{0,30}")


def list_tools() -> list[str]:
    return sorted(f[:-4] for f in os.listdir(TOOLS) if f.endswith(".lua"))


def _read(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


def _strip_comments(src: str) -> str:
    src = re.sub(r"--\[\[.*?\]\]", "", src, flags=re.S)
    return re.sub(r"--[^\n]*", "", src)


def lint(src: str) -> list[str]:
    """Problems in Lua source, [] if none."""
    code = _strip_comments(src)
    problems = []
    for pat, why in _FORBIDDEN:
        if pat.search(code):
            problems.append(f"forbidden: {why}")
    for m in _MONITOR_CALL.finditer(code):
        arg = m.group(1)
        lit = re.fullmatch(r'"([^"\\]*)"|\'([^\'\\]*)\'', arg)
        if not lit:
            problems.append(f"rfi.monitor with a non-literal argument: {arg!r}")
            continue
        cmd = lit.group(1) if lit.group(1) is not None else lit.group(2)
        if cmd not in MONITOR_ALLOWED:
            problems.append(f"rfi.monitor({cmd!r}) is not in MONITOR_ALLOWED")
    if re.search(r"\brfi\s*\[", code):
        problems.append("indexing rfi with [] hides calls from this lint")
    return problems


def lua_value(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        if v != v or v in (float("inf"), float("-inf")):
            raise ValueError("settings must be finite numbers")
        return repr(v)
    if isinstance(v, str):
        if any(c in v for c in "\\\"\n\r\0"):
            raise ValueError(f"setting text may not contain quotes, backslashes or newlines: {v!r}")
        return f'"{v}"'
    raise TypeError(f"unsupported setting type {type(v).__name__}")


def parse_setting(text: str):
    """'10' -> 10, '0.5' -> 0.5, 'true' -> True, anything else -> str."""
    low = text.lower()
    if low in ("true", "false"):
        return low == "true"
    try:
        return int(text)
    except ValueError:
        pass
    try:
        return float(text)
    except ValueError:
        return text


def minify(src: str) -> str:
    """Drop comments, indentation and blank lines (string literals are kept:
    a "--" inside quotes is not a comment). Uploads over the Lua console move
    ~180 bytes per command, so this roughly halves the time to deploy."""
    out = []
    for line in src.splitlines():
        q, i = None, 0
        while i < len(line):
            c = line[i]
            if q:
                if c == "\\":
                    i += 1
                elif c == q:
                    q = None
            elif c in "\"'":
                q = c
            elif line.startswith("--", i):
                line = line[:i]
                break
            i += 1
        line = line.strip()
        if line:
            out.append(line)
    return "\n".join(out) + "\n"


def pack(name: str, settings: dict | None = None, *, compact=True) -> str:
    """Return the packed, linted source of tool `name` (minified unless compact=False)."""
    if not _NAME.fullmatch(name) or name not in list_tools():
        raise ValueError(f"unknown tool {name!r}; have {', '.join(list_tools())}")
    settings = settings or {}
    for k in settings:
        if not _NAME.fullmatch(k):
            raise ValueError(f"bad setting name {k!r}")
    cfg = ", ".join(f"{k} = {lua_value(v)}" for k, v in sorted(settings.items()))
    lib, body = _read(LIB), _read(os.path.join(TOOLS, name + ".lua"))
    out = (
        f"-- ExtraLytro tool '{name}' (packed by extralytro/luatools.py; edit extralytro/lua/tools/{name}.lua)\n"
        f"XLY_CONFIG = {{ {cfg} }}\n"
        "local xly = (function()\n" + lib + "\nend)()\n"
        + body
    )
    problems = lint(out)
    if problems:
        raise ValueError(f"{name}: " + "; ".join(problems))
    return minify(out) if compact else out


def focus_positions(home: int, count: int, step: int, lo: int, hi: int) -> list[int]:
    """A centred focus bracket clamped into [lo, hi] (the lens table's calibrated
    range for the current zoom, as ExtraStudio's lens.focus_range gives it)."""
    if count < 2 or step <= 0 or lo >= hi:
        raise ValueError("need count >= 2, step > 0 and lo < hi")
    first = home - step * (count - 1) / 2
    pos = [int(round(first + step * i)) for i in range(count)]
    shift = max(lo - pos[0], 0) - max(pos[-1] - hi, 0)
    pos = [p + shift for p in pos]
    if pos[0] < lo or pos[-1] > hi:
        raise ValueError(f"{count} steps of {step} don't fit in {lo}..{hi}")
    return pos


_SETTING = re.compile(r'^\s*([a-z][a-z0-9_]*)\s*=\s*("[^"\\]*"|-?[\d.]+|true|false)\s*,?\s*(?:--\s*(.*))?$')


def tool_info(name: str) -> dict:
    """What an app needs to offer a tool: its summary (the header comment) and
    its settings [{name, default, type, help}], read from the xly.config({...})
    block of the source. The shared `usb` setting is left out: deploy sets it."""
    if name not in list_tools():
        raise ValueError(f"unknown tool {name!r}")
    src = _read(os.path.join(TOOLS, name + ".lua"))
    head = []
    for line in src.splitlines():
        if not line.startswith("--"):
            break
        head.append(line[2:].strip())
    summary = " ".join(head).strip()
    block = re.search(r"xly\.config\(\{(.*?)\n\}\)", src, re.S)
    settings = []
    for line in (block.group(1).splitlines() if block else []):
        m = _SETTING.match(line)
        if not m:
            continue
        key, raw, help_ = m.group(1), m.group(2), (m.group(3) or "").strip()
        if raw.startswith('"'):
            val, typ = raw[1:-1], "string"
        elif raw in ("true", "false"):
            val, typ = raw == "true", "bool"
        else:
            val = float(raw) if "." in raw else int(raw)
            typ = "number"
        settings.append({"name": key, "default": val, "type": typ, "help": help_})
    return {"name": name, "summary": summary, "settings": settings}


CONFIG_SLOT = "%XLY_CONFIG%"


def export_bundle(out_dir: str) -> list[str]:
    """Write, for apps that can't run this module (ExtraCompanion, Dart):
    <tool>.lua.tmpl — the packed, linted, minified tool with CONFIG_SLOT where
    the settings go ("XLY_CONFIG = { %XLY_CONFIG% }" -> "XLY_CONFIG = { count = 5, … }"),
    and tools.json — tool_info() for every tool plus the slot and value rules.
    The app must format values exactly as lua_value() does."""
    import json
    os.makedirs(out_dir, exist_ok=True)
    written, infos = [], []
    for name in list_tools():
        src = pack(name, {})
        first, rest = src.split("\n", 1)
        if first != "XLY_CONFIG = {  }":
            raise RuntimeError(f"{name}: unexpected first line {first!r}")
        tmpl = f"XLY_CONFIG = {{ {CONFIG_SLOT} }}\n" + rest
        path = os.path.join(out_dir, name + ".lua.tmpl")
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(tmpl)
        written.append(path)
        infos.append(tool_info(name))
    manifest = {
        "version": 1,
        "config_slot": CONFIG_SLOT,
        "camera_dir": CAMERA_DIR,
        "value_rules": "numbers finite; bools true/false; strings in double quotes and "
                       "free of \\\" \\\\ newline NUL; keys [a-z][a-z0-9_]{0,30}; "
                       "set usb=true when connected over USB",
        "launch": {
            "command": "rfilua2 " + CAMERA_DIR + "/<tool>.lua k=v ...",
            "value_pattern": ARG_VALUE.pattern,
            "key_pattern": _NAME.pattern,
            "max_length": MAX_LAUNCH,
            "note": "the tool must already be installed (ExtraStudio or luatools.deploy); "
                    "launch values override its packed settings",
        },
        "tools": infos,
    }
    path = os.path.join(out_dir, "tools.json")
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(manifest, f, indent=2)
    written.append(path)
    return written


def read_log(cam, name: str) -> str:
    """The tool's log file from the camera ('' if there is none yet)."""
    try:
        return cam.download_file(log_file(name)).decode("latin-1")
    except Exception:
        return ""


def camera_path(name: str) -> str:
    return f"{CAMERA_DIR}/{name}.lua"


# Launch arguments end up inside a Lua string literal (rfi.argstr = "<line>",
# built by the firmware with plain %s), so they must never hold a quote,
# backslash, newline or other control character. ExtraCompanion's safety.dart
# enforces the same pattern.
ARG_VALUE = re.compile(r"[A-Za-z0-9_.,:/+-]{1,64}")
MAX_LAUNCH = 240


def launch_command(name: str, settings: dict | None = None) -> str:
    """`rfilua2 i:/lua/<name>.lua k=v ...`: run an installed tool with settings
    given at launch (they override the packed ones; see xly.config).
    NEEDS-HW: rfi.argstr is read from the firmware code, not yet seen live."""
    if not _NAME.fullmatch(name):
        raise ValueError(f"bad tool name {name!r}")
    parts = [f"rfilua2 {camera_path(name)}"]
    for k, v in sorted((settings or {}).items()):
        if not _NAME.fullmatch(k):
            raise ValueError(f"bad setting name {k!r}")
        if isinstance(v, bool):
            v = "true" if v else "false"
        elif isinstance(v, (int, float)):
            if v != v or v in (float("inf"), float("-inf")):
                raise ValueError("settings must be finite numbers")
            v = repr(v)
        v = str(v)
        if not ARG_VALUE.fullmatch(v):
            raise ValueError(f"setting {k}={v!r} has characters a launch line can't carry")
        parts.append(f"{k}={v}")
    cmd = " ".join(parts)
    if len(cmd) > MAX_LAUNCH:
        raise ValueError(f"launch line is {len(cmd)} chars (max {MAX_LAUNCH})")
    return cmd


def camera_file(name: str) -> str:
    return "I:\\LUA\\" + name.upper() + ".LUA"


def log_file(name: str) -> str:
    return "I:\\LUA\\" + name.upper() + ".LOG"


def deploy(cam, name: str, settings: dict | None = None, *, run=False, native=None,
           progress=None) -> str:
    """Upload a packed tool to i:/lua/<name>.lua; optionally start it.

    native=None tries the wire-protocol upload (camfiles.put_file_native: Wi-Fi
    only, not yet verified on hardware) and falls back to the slower, verified
    Lua-console upload; True/False force one. Over USB (cam.transport == "usb")
    the tool is told to bring up the viewfinder itself (setting usb=true).
    """
    from . import camfiles
    settings = dict(settings or {})
    usb = getattr(cam, "transport", "") == "usb"
    settings.setdefault("usb", usb)
    data = pack(name, settings).encode("utf-8")
    win = camera_file(name)
    can_native = hasattr(cam, "_send") and not usb
    if native is None:
        native = can_native
    done = False
    if native:
        try:
            camfiles.put_file_native(cam, win, data, progress=progress)
            done = True
        except Exception:
            if not can_native:
                raise
    if not done:
        camfiles.put_file(cam, win, data, progress=progress)
    out = ""
    if run:
        out = cam.shell(f"rfilua2 {camera_path(name)}")
    return out


def main(argv=None):
    """python -m extralytro.luatools list | info <tool> | pack <tool> [k=v ...] | export <dir>"""
    import json
    import sys
    a = list(sys.argv[1:] if argv is None else argv)
    if not a or a[0] == "list":
        print("\n".join(list_tools()))
    elif a[0] == "info" and len(a) == 2:
        print(json.dumps(tool_info(a[1]), indent=2))
    elif a[0] == "pack" and len(a) >= 2:
        settings = dict(kv.split("=", 1) for kv in a[2:])
        sys.stdout.write(pack(a[1], {k: parse_setting(v) for k, v in settings.items()}))
    elif a[0] == "export" and len(a) == 2:
        print("\n".join(export_bundle(a[1])))
    else:
        print(main.__doc__)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
