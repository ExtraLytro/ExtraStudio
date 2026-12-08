"""Read-only view of the camera's settings database.

The F01 keeps its settings in RAM (`rfisettings` prints them all) and saves them
to three JSON files on flash when the UI changes mode:

  B:\\SETTINGS.TXT  camera behaviour: manual exposure values, ND, Wi-Fi, logging
  B:\\USER.TXT      the owner's choices and counters (manual mode, share passphrase)
  B:\\STATE.TXT     internal state: calibration done, clock valid, ...

This module only READS (the `rfisettings` dump and the three files); it never
writes a setting. Writes are confined to extralytro.shooting's allowlist.

`rfisettings` prints "Key: value" pairs, colour-coded, strings in quotes, one
blank line apart, in RAM order. Comparing it with the files shows changes that
are in RAM but not saved yet, and entries that exist only in RAM. (Seen on
2026-12-07: a number-typed duplicate `EnableManualControls: 0`, left from a
2026-12-06 test, in RAM only; the files are clean and it goes on a reboot.)
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

FILES = ("SETTINGS", "USER", "STATE")
SECRET_KEYS = {"ShareModePassphrase", "ManualAuthToken"}
_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_LINE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*):\s?(.*?)\s*$")

# What each setting means, as far as it is understood. "measured" = checked on
# hardware (see ROADMAP); the rest are read from the name and the values seen.
MEANING = {
    "Version": "Settings format version",
    "ForceDefaultImage": "Factory/debug option (name only)",
    "LogErrors": "Write errors to the camera log",
    "LogWarnings": "Write warnings to the camera log",
    "SensorGainManualValue": "Manual-mode sensor gain; ISO = 50 × gain (measured)",
    "ExposureManualValue": "Manual-mode shutter time in seconds (measured)",
    "ExposureCompensation": "Exposure compensation for auto exposure; 1 = about 2 stops; only rfievcomp applies it at once (measured)",
    "NDFilterManualOverrideEnabled": "ND filter forced by hand instead of auto (measured)",
    "NDFilterManualEngaged": "With the override on: ND filter in (true) or out (measured)",
    "EnableBipos": "Factory option (BIPOS calibration; name only)",
    "LvFlickerFrequency": "Mains frequency (Hz) for live-view anti-flicker",
    "UiMenuOmitLastEntries": "Number of menu entries hidden at the end (factory)",
    "DHCPEnabled": "Wi-Fi: get an address by DHCP",
    "DynamicAPMode": "Wi-Fi: camera runs its own access point",
    "ManualIPAddress": "Wi-Fi: fixed address (when DHCP is off)",
    "ManualNetmask": "Wi-Fi: fixed netmask",
    "ManualDefaultGateway": "Wi-Fi: fixed gateway",
    "ManualDNSServer": "Wi-Fi: fixed DNS server",
    "ManualESSID": "Wi-Fi: network name for joining a network",
    "ManualAuthType": "Wi-Fi: security of that network (NONE, ...)",
    "ManualAuthToken": "Wi-Fi: password of that network (secret)",
    "DiscoveryTimeoutS": "Wi-Fi: discovery timeout, seconds",
    "WifiShutdownOnPowerButton": "Turn Wi-Fi off with the power button",
    "VersionUser": "User-settings format version",
    "DisplayLanguage": "Menu language (0 = English)",
    "CreativeModePopupCount": "Times the creative-mode tip was shown",
    "CaptureCount": "Photos taken (counter)",
    "LastBatteryLevel": "Battery level at the last save (0–1)",
    "LastStorageRemainingLevel": "Free storage at the last save (0–1)",
    "LastShotsRemaining": "Photos left at the last save",
    "EnableManualControls": "Manual shutter + ISO on (measured)",
    "CreativeModeOn": "Creative (refocus-range) mode on",
    "ShareModeESSID": "Camera's own Wi-Fi network name (empty = default)",
    "ShareModePassphrase": "Camera's own Wi-Fi password (secret)",
    "VersionInternal": "Internal-state format version",
    "DemodCalDone": "Factory demodulation calibration done",
    "HotPixelCalDone": "Factory hot-pixel calibration done (C:\\T2CALIB\\HOTPIXEL.RAW)",
    "RecoverMissingCalibration": "Rebuild missing calibration on boot",
    "RealTimeClockValid": "The clock has been set",
    "FirstPcConnectionMade": "The camera has been connected to a computer",
    "VerifyCalibrationFilesRebootsRemaining": "Boots left that re-check calibration files",
}


@dataclass
class Setting:
    key: str
    value: str                    # as printed (strings without quotes)
    kind: str                     # "bool", "int", "float", "string"
    file: str = ""                # SETTINGS / USER / STATE, or "" (RAM only)
    saved: str | None = None      # the value in that file, same formatting
    notes: list = field(default_factory=list)

    @property
    def secret(self):
        return self.key in SECRET_KEYS

    @property
    def meaning(self):
        return MEANING.get(self.key, "")

    @property
    def unsaved(self):
        return self.saved is not None and not same_value(self.value, self.saved, self.kind)


def _kind(raw: str) -> str:
    if raw.startswith('"'):
        return "string"
    if raw in ("true", "false"):
        return "bool"
    if re.fullmatch(r"-?\d+", raw):
        return "int"
    return "float"


def parse_dump(text: str) -> list[tuple[str, str, str]]:
    """`rfisettings` output -> [(key, value, kind)] in RAM order."""
    out = []
    for line in _ANSI.sub("", text).splitlines():
        if line.strip().endswith(">"):            # the shell prompt
            continue
        m = _LINE.match(line)
        if not m:
            continue
        key, raw = m.group(1), m.group(2)
        kind = _kind(raw)
        val = raw[1:-1] if kind == "string" and raw.endswith('"') and len(raw) >= 2 else raw
        out.append((key, val, kind))
    return out


def _fmt(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    return str(v)


def same_value(a: str, b: str, kind: str) -> bool:
    if kind in ("float", "int"):
        try:
            return abs(float(a) - float(b)) <= 1e-9 * max(1.0, abs(float(b)))
        except ValueError:
            return a == b
    return a == b


def combine(dump: str, files: dict) -> list[Setting]:
    """Join the RAM dump with the saved files ({"SETTINGS": dict | None, ...})."""
    where = {}
    for name in FILES:
        for k, v in (files.get(name) or {}).items():
            where.setdefault(k, (name, v))
    out, seen = [], {}
    for key, val, kind in parse_dump(dump):
        s = Setting(key, val, kind)
        if key in where:
            fname, fval = where[key]
            s.file, s.saved = fname, _fmt(fval)
            if isinstance(fval, bool) and kind != "bool":
                s.notes.append(f"typed {kind} in RAM but bool in {fname}.TXT")
                s.file, s.saved = "", None          # not the entry that file saves
        if key in seen:
            s.notes.append("duplicate entry in RAM")
            seen[key].notes.append("duplicate entry in RAM")
        seen[key] = s
        if not s.file:
            s.notes.append("in RAM only (not in any settings file)")
        out.append(s)
    in_ram = {s.key for s in out}
    for name in FILES:
        for k, v in (files.get(name) or {}).items():
            if k not in in_ram:
                s = Setting(k, "", _kind(json.dumps(v)) if not isinstance(v, str) else "string",
                            file=name, saved=_fmt(v))
                s.notes.append(f"in {name}.TXT but not in RAM")
                out.append(s)
    for s in out:
        if s.unsaved:
            s.notes.append(f"changed in RAM, not saved yet ({name_of(s.file)} has {s.saved})")
    return out


def name_of(f):
    return f"{f}.TXT" if f else "no file"


def parse_file(raw: bytes):
    """A settings file's JSON, or None if unreadable."""
    try:
        return json.loads(raw.decode("utf-8", "replace").strip("\x00 \r\n"))
    except ValueError:
        return None


def _sh(cam, cmd):
    if getattr(cam, "transport", "") == "usb":
        return cam.shell(cmd, timeout=10)
    return cam.shell(cmd)


def read(cam) -> tuple[list[Setting], str, dict]:
    """Read the settings DB and the three files from the camera (read-only).
    Returns (settings, raw dump, {file: raw bytes or None})."""
    dump = _sh(cam, "rfisettings")
    raw_files, parsed = {}, {}
    for name in FILES:
        try:
            raw_files[name] = cam.download_file(f"B:\\{name}.TXT")
        except Exception:                 # noqa: BLE001 - shown as missing
            raw_files[name] = None
        parsed[name] = parse_file(raw_files[name]) if raw_files[name] else None
    return combine(dump, parsed), dump, raw_files


def to_json(settings: list[Setting], show_secrets=False) -> dict:
    """Export form; secrets are masked unless asked for."""
    return {"settings": [
        {"key": s.key, "value": s.value if show_secrets or not s.secret else "••••",
         "type": s.kind, "file": name_of(s.file),
         **({"saved": s.saved if show_secrets or not s.secret else "••••"}
            if s.saved is not None else {}),
         "meaning": s.meaning, "notes": s.notes} for s in settings]}
