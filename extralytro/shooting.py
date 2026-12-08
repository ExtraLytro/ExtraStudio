"""Manual exposure for tethered shots, through the camera's own manual mode.

The F01 firmware has a manual mode of its own, kept in its settings DB
(probed on hardware 2026-12-06, fw 1.0a208):

  EnableManualControls   bool   B:\\USER.TXT      manual shutter + ISO on/off
  ExposureManualValue    float  B:\\SETTINGS.TXT  shutter time in SECONDS
  SensorGainManualValue  float  B:\\SETTINGS.TXT  sensor gain; ISO = 50 x gain
  ExposureCompensation   float  B:\\SETTINGS.TXT  EV bias for auto exposure
  NDFilterManualOverrideEnabled / NDFilterManualEngaged   bool   ND filter

Verified: 0.01 s + gain 400 -> .TXT says 1/100 s, ISO 20000, manual/manual;
1/60 s + gain 4 -> 1/60 s, ISO 200. `rficapture` honours the settings.

How the console commands behave (all verified):
  * read:  `rfigetsetting x <Key>` -> "<Key> : <value>" (the type word is ignored;
    bools read back as 0/1). `rfigetsettingex` treats its first word as the type.
  * write floats: `rfisetsettingex float <Key> <value>`.
  * write bools:  `rfisetsetting bool <Key> 0|1`. `rfisetsettingex bool` rejects
    every value form, and `rfisetsettingex int` on a bool key ADDS a second,
    int-typed entry with the same name (RAM only until the next save; it was
    cleaned up). So every write goes through _set() below and nothing else.
  * write ExposureCompensation: `rfievcomp <value>` only. A settings write
    changes the DB but auto exposure reads it only at startup, so it did
    nothing (2026-12-08: auto, -1 and +1 gave the same 1/60 s ISO 1276).
    `rfievcomp` saves the setting AND hands it to auto exposure (RfiIq.c; see
    FINDINGS.md). Its unit is about 2 real stops: see EV_PER_CAMERA_UNIT.
  * The settings are saved to flash when the camera changes UI mode (e.g.
    `rfiusb 0/1`), not on each write. `rfiresetsetting` does not trigger a save.

Studio only switches manual mode on for the shot and restores the previous
values straight after, so the camera behaves as before when used by hand (its
menu may not offer a way back out of manual mode).
"""
from __future__ import annotations

import json
import math
import os
import re
from dataclasses import dataclass

ISO_PER_GAIN = 50.0

# The original Lytro's manual-mode limits: 1/250 s to 8 s, ISO 80 to 3200 (the
# menus offer ISO_STOPS). ISO 50 (gain 1.0, the sensor's base) is allowed too,
# because auto exposure uses it in bright light and bracketing meters from it.
SHUTTER_MIN, SHUTTER_MAX = 1 / 250, 8.0
ISO_MIN, ISO_MAX = 50, 3200
# The sensor's analog gain tops out at 15.875 (ISO 794): measured 2026-12-07 at
# 1/60 s, manual ISO 794, 1600 and 3200 gave the same gain and the same raw
# (mean 20.8 above black), and every auto shot recorded above 794 has that gain.
# The camera still accepts higher values, so ISO_MAX stays for validation, but
# nothing offers or counts on them.
ISO_REAL_MAX = 794
EV_MIN, EV_MAX = -2.0, 2.0
# Studio's EV is real stops; the camera's compensation unit is bigger. Measured
# 2026-12-08 (USB, bright scene, 0 = 1/60 s ISO 1276), camera value -> stops:
# -1/3 -> -0.74, -0.5 -> -0.88, -1 -> -1.96, -2 -> -3.02, +1 -> +1.77 (ISO hit
# 3200). So Studio's +-2 EV is sent as +-1.
EV_PER_CAMERA_UNIT = 2.0

SHUTTER_STOPS = [1 / 250, 1 / 200, 1 / 160, 1 / 125, 1 / 100, 1 / 80, 1 / 60, 1 / 50,
                 1 / 40, 1 / 30, 1 / 25, 1 / 20, 1 / 15, 1 / 13, 1 / 10, 1 / 8, 1 / 6,
                 1 / 5, 1 / 4, 0.3, 0.4, 0.5, 0.6, 0.8, 1.0, 1.3, 1.6, 2.0, 2.5, 3.2,
                 4.0, 5.0, 6.0, 8.0]
ISO_STOPS = [80, 100, 125, 160, 200, 250, 320, 400, 500, 640, 800]   # see ISO_REAL_MAX

# Only these keys may ever be written, each with its one known-good setter.
KEYS = {
    "EnableManualControls": "bool",
    "ExposureManualValue": "float",
    "SensorGainManualValue": "float",
    "ExposureCompensation": "float",
    "NDFilterManualOverrideEnabled": "bool",
    "NDFilterManualEngaged": "bool",
}

ND_AUTO, ND_IN, ND_OUT = "auto", "in", "out"


def shutter_label(s: float) -> str:
    if s >= 0.3:
        return f"{s:g} s"
    return f"1/{round(1 / s)} s"


@dataclass
class Exposure:
    """What to shoot with. manual=False means the camera's auto exposure, with
    `ev` as compensation. manual=True uses `shutter` (seconds) and `iso`."""
    manual: bool = False
    shutter: float = 1 / 60
    iso: int = 200
    ev: float = 0.0
    nd: str = ND_AUTO

    def validate(self):
        if self.manual:
            if not SHUTTER_MIN * 0.999 <= self.shutter <= SHUTTER_MAX * 1.001:
                raise ValueError(f"shutter {self.shutter} s is outside "
                                 f"{shutter_label(SHUTTER_MIN)}..{shutter_label(SHUTTER_MAX)}")
            if not ISO_MIN <= self.iso <= ISO_MAX:
                raise ValueError(f"ISO {self.iso} is outside {ISO_MIN}..{ISO_MAX}")
        if not EV_MIN <= self.ev <= EV_MAX:
            raise ValueError(f"EV {self.ev:+g} is outside {EV_MIN:+g}..{EV_MAX:+g}")
        if self.nd not in (ND_AUTO, ND_IN, ND_OUT):
            raise ValueError(f"unknown ND filter mode {self.nd!r}")
        return self

    def settings(self) -> dict:
        """The settings-DB values for this exposure."""
        self.validate()
        out = {
            "EnableManualControls": self.manual,
            "ExposureCompensation": 0.0 if self.manual else float(self.ev) / EV_PER_CAMERA_UNIT,
            "NDFilterManualOverrideEnabled": self.nd != ND_AUTO,
            "NDFilterManualEngaged": self.nd == ND_IN,
        }
        if self.manual:
            out["ExposureManualValue"] = float(self.shutter)
            out["SensorGainManualValue"] = self.iso / ISO_PER_GAIN
        return out

    def describe(self) -> str:
        nd = "" if self.nd == ND_AUTO else f", ND {self.nd}"
        if self.manual:
            return f"manual {shutter_label(self.shutter)}, ISO {self.iso}{nd}"
        ev = f" {self.ev:+g} EV" if self.ev else ""
        return f"auto{ev}{nd}"


# -- bracketing ---------------------------------------------------------------

BRACKET_COUNTS = (3, 5)
BRACKET_STEPS = (1 / 3, 2 / 3, 1.0, 2.0)


def bracket_offsets(count: int, step: float) -> list:
    """EV offsets in shooting order: 0 first (it meters an auto bracket), then
    -step, +step, -2 step, +2 step."""
    if count < 1 or count % 2 == 0:
        raise ValueError("a bracket needs an odd number of shots")
    out = [0.0]
    for k in range(1, count // 2 + 1):
        out += [-k * step, k * step]
    return out


def shift(base: Exposure, ev: float):
    """A manual exposure `ev` stops brighter than `base` (negative = darker).

    The shutter takes the change first; whatever the shutter range can't absorb
    goes into ISO, up to ISO_REAL_MAX (higher ISO doesn't brighten the raw).
    Returns (exposure, ev actually achieved): at the limits of both the result
    is clamped and the achieved EV is smaller."""
    if not base.manual:
        raise ValueError("shift() needs a manual base exposure")
    want = base.shutter * 2 ** ev
    shutter = min(max(want, SHUTTER_MIN), SHUTTER_MAX)
    rest = want / shutter                       # factor left for the ISO
    real = min(base.iso, ISO_REAL_MAX)          # what the sensor really used
    iso = int(round(min(max(real * rest, ISO_MIN), ISO_REAL_MAX)))
    got = math.log2((shutter * iso) / (base.shutter * real))
    return Exposure(manual=True, shutter=shutter, iso=iso, nd=base.nd), round(got, 3)


_GRS_RE = re.compile(r"GRS Exposure duration: ([\d.]+) us")
_GAIN_RE = re.compile(r"Target Gain: ([\d.]+)")
_ND_RE = re.compile(r"ND filter is (in|out)", re.I)


def parse_metering(console: str):
    """(shutter seconds, sensor gain) the camera used for a capture, from its
    console log, or None. Verified: the shutter matches the .TXT exactly. The
    gain is the RAW's real sensor gain; ISO = 50 x gain reproduces it in manual
    mode. (An auto shot's .TXT `iso` is ~3x higher than 50 x gain: 15.88 gain
    was recorded as ISO 2430, so the .TXT value is not used for metering.)"""
    t, g = _GRS_RE.search(console), _GAIN_RE.search(console)
    if not (t and g):
        return None
    return float(t.group(1)) / 1e6, float(g.group(1))


def nd_engaged(cam):
    """True/False from the lens driver (`rfitamron ?`), or None if unknown."""
    m = _ND_RE.search(_sh(cam, "rfitamron ?"))
    return None if not m else m.group(1).lower() == "in"


def metered_base(shutter: float, gain: float, nd=None) -> Exposure:
    iso = int(round(min(max(gain * ISO_PER_GAIN, ISO_MIN), ISO_MAX)))
    shutter = min(max(shutter, SHUTTER_MIN), SHUTTER_MAX)
    return Exposure(manual=True, shutter=shutter, iso=iso,
                    nd=ND_AUTO if nd is None else (ND_IN if nd else ND_OUT))


def _sh(cam, cmd: str) -> str:
    if getattr(cam, "transport", "") == "usb":
        return cam.shell(cmd, timeout=4)
    return cam.shell(cmd)


def _parse(kind: str, raw: str):
    if kind == "bool":
        return raw.strip().lower() in ("1", "true")
    return float(raw)


def get(cam, key: str):
    if key not in KEYS:
        raise KeyError(key)
    out = _sh(cam, f"rfigetsetting x {key}")
    m = re.search(rf"{key} : (\S+)", out)
    if not m:
        raise RuntimeError(f"could not read the camera setting {key}: {out.strip()[-120:]!r}")
    return _parse(KEYS[key], m.group(1))


def _set(cam, key: str, value):
    kind = KEYS[key]                       # KeyError for anything not allowlisted
    done = "successfully"
    if key == "ExposureCompensation":
        cmd, done = f"rfievcomp {float(value):.6f}", "Set exposure compensation"
    elif kind == "bool":
        cmd = f"rfisetsetting bool {key} {1 if value else 0}"
    else:
        cmd = f"rfisetsettingex float {key} {float(value):.6f}"
    out = _sh(cam, cmd)
    if done not in out:
        raise RuntimeError(f"camera refused {cmd!r}: {out.strip()[-120:]!r}")
    back = get(cam, key)
    ok = back == bool(value) if kind == "bool" else abs(back - float(value)) <= 1e-4 * max(1, abs(value))
    if not ok:
        raise RuntimeError(f"{key} reads back {back!r} after setting {value!r}")


def read_settings(cam, keys=None) -> dict:
    return {k: get(cam, k) for k in (keys or KEYS)}


def apply(cam, values: dict):
    """Write settings (allowlisted keys only). Manual-mode switch goes last so
    the values are in place before it turns on."""
    order = sorted(values, key=lambda k: k == "EnableManualControls")
    for k in order:
        _set(cam, k, values[k])


class exposure_applied:
    """Apply an Exposure for one shot, then put back whatever the camera had
    before (also on errors). Use as a context manager or call start()/restore().

    `journal` (a file path) records the original values before anything is
    changed and is removed once they are restored, so if the camera or the PC
    dies mid-shot, recover() can put them back on the next connect.
    """

    def __init__(self, cam, exposure: Exposure | None, journal=None):
        self.cam = cam
        self.exposure = exposure
        self.journal = journal
        self.saved = None
        self.changed = False

    def start(self):
        self.change(self.exposure)
        return self

    def change(self, exposure: Exposure | None):
        """Switch to another exposure mid-session (e.g. the next bracket frame).
        Originals are remembered the first time each key is touched, and only
        keys whose value differs are written. Returns True if anything changed."""
        if exposure is None:
            return False
        values = exposure.settings()
        current = read_settings(self.cam, list(values))
        diff = {k: v for k, v in values.items() if current[k] != v}
        if not diff:
            return False
        saved = dict(self.saved or {})
        for k in diff:
            saved.setdefault(k, current[k])
        self.saved = saved
        self.changed = True
        if self.journal:
            os.makedirs(os.path.dirname(os.path.abspath(self.journal)), exist_ok=True)
            with open(self.journal, "w", encoding="utf-8") as f:
                json.dump(self.saved, f)
        try:
            apply(self.cam, diff)
        except Exception:
            self.restore()
            raise
        return True

    def restore(self):
        if self.saved is not None:
            apply(self.cam, self.saved)
            self.saved = None
            if self.journal and os.path.exists(self.journal):
                os.remove(self.journal)

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.restore()
        return False


def recover(cam, journal) -> dict | None:
    """Put back settings left over from an interrupted shot. Returns them, or
    None when there was nothing to do."""
    if not journal or not os.path.exists(journal):
        return None
    with open(journal, encoding="utf-8") as f:
        saved = json.load(f)
    saved = {k: v for k, v in saved.items() if k in KEYS}
    apply(cam, saved)
    os.remove(journal)
    return saved
