"""Time-lapse: a series of single shots at a fixed interval, driven from Studio.

Each frame is an ordinary tethered shot (extralytro.capture.capture, verified on
the camera over USB) followed by an import, so a time-lapse is only as new as this
scheduler. The Camera tab owns the Qt timer and the camera queue; `Timelapse`
decides when the next frame is due and when to stop, and has no Qt in it so it can
be tested on its own.

Schedule: frame k is due at start + k * interval. A frame that runs past the next
slot (slow import, Wi-Fi) is followed by the next frame as soon as the camera is
free, without trying to catch up on missed slots.

Stops by itself when the frame count is reached, when the battery is under
camops.LOW_BATTERY and not charging (Studio then gives the camera its idle
power-off back, so it would switch off mid-run anyway), when free space is under
MIN_FREE_BYTES, or after MAX_FAILURES failed frames in a row.
"""
from __future__ import annotations

import time

from extralytro import camops

# seconds. Over USB a frame (wake the viewfinder, shoot, find it, download
# ~17 MB) takes ~22 s (measured 2026-12-07), so 30 s is the shortest that keeps up.
INTERVALS = (30, 60, 120, 300, 600, 900, 1800, 3600)
# a frame plus its dark frame (shoot both, find them, download ~34 MB)
DARK_MIN_INTERVAL = 60
MIN_FREE_BYTES = 200_000_000     # a RAW + its files is ~17 MB; leave room
MAX_FAILURES = 3


def interval_label(s: int) -> str:
    if s < 60:
        return f"{s} s"
    if s < 3600:
        return f"{s // 60} min"
    return f"{s // 3600} h"


def duration_label(s: float) -> str:
    s = int(round(s))
    h, m = divmod(s // 60, 60)
    if h:
        return f"{h} h {m:02d} min"
    if m:
        return f"{m} min"
    return f"{s} s"


class Timelapse:
    """count: frames to take, or 0 for "until stopped"."""

    def __init__(self, interval: float, count: int = 0, clock=time.monotonic):
        if interval <= 0:
            raise ValueError("interval must be positive")
        self.interval = float(interval)
        self.count = int(count)
        self.clock = clock
        self.id = time.strftime("%Y-%m-%dT%H:%M:%S")
        self.start = None
        self.slot = 0           # schedule position of the next frame
        self.taken = 0          # frames that produced a photo
        self.attempts = 0       # frames tried (successful or not); `count` limits this
        self.failures = 0       # consecutive failures
        self.stopped = None     # reason, once finished
        self.busy = False

    # -- schedule ----------------------------------------------------------
    def begin(self):
        self.start = self.clock()

    def next_due(self) -> float:
        """Monotonic time the next frame is due."""
        return self.start + self.slot * self.interval

    def wait(self) -> float:
        """Seconds until the next frame may start (0 = now)."""
        if self.start is None or self.busy or self.stopped:
            return float("inf")
        return max(0.0, self.next_due() - self.clock())

    def frame_started(self):
        self.busy = True

    def frame_done(self, new_photos: int, error: str | None = None) -> str | None:
        """Record a finished frame. Returns the stop reason if the run is over."""
        self.busy = False
        self.attempts += 1
        # next slot; slots that already passed while this frame ran are skipped,
        # so a late frame is followed by one immediate frame, not a burst
        self.slot = max(self.slot + 1, int((self.clock() - self.start) // self.interval))
        if new_photos and not error:
            self.taken += 1
            self.failures = 0
        else:
            self.failures += 1
            if self.failures >= MAX_FAILURES:
                return self.stop(f"{MAX_FAILURES} frames in a row failed"
                                 + (f" (last: {error})" if error else ""))
        if self.count and self.attempts >= self.count:
            return self.stop("done")
        return None

    def check_camera(self, battery: dict, free: int | None) -> str | None:
        """Before a frame: stop if the camera can't safely take it."""
        if not camops.awake_ok(battery):
            return self.stop(f"battery under {camops.LOW_BATTERY}% and not charging")
        if free is not None and free < MIN_FREE_BYTES:
            return self.stop(f"camera storage nearly full ({free / 1e6:.0f} MB free)")
        return None

    def stop(self, reason: str) -> str:
        """End the run. A frame already in progress still finishes (busy stays set
        until frame_done), so its photo is imported."""
        if not self.stopped:
            self.stopped = reason
        return self.stopped

    # -- labels ------------------------------------------------------------
    def frame_meta(self, index: int) -> dict:
        """item.json entry for one imported frame."""
        return {"timelapse": {"id": self.id, "index": index, "interval": self.interval,
                              "count": self.count or None}}

    def describe(self) -> str:
        n = f"{self.count} frames" if self.count else "until stopped"
        s = f"every {interval_label(int(self.interval))}, {n}"
        if self.count:
            s += f" (~{duration_label((self.count - 1) * self.interval)})"
        return s


def job_frame(cam, exposure=None, journal=None, check=True, dark=False, progress=None):
    """One time-lapse frame: check battery/storage, shoot, find the new photo(s);
    with `dark`, a dark frame at the frame's exposure right after it (same sensor
    temperature).

    Returns {"battery", "free", "new", "darks"}; "new" is None when the checks were
    the only thing done (the caller decides whether to stop). "darks" is
    [(dark capture, photo key "folder/stem")]."""
    from .camera_tab import job_shoot, shoot_darks
    battery, free = {}, None
    if check:
        try:
            battery = camops.battery_status(cam)
        except Exception:                 # noqa: BLE001
            pass
        try:
            free = camops.storage_free(cam)
        except Exception:                 # noqa: BLE001
            pass
        if not camops.awake_ok(battery) or (free is not None and free < MIN_FREE_BYTES):
            return {"battery": battery, "free": free, "new": None}
    new = job_shoot(cam, exposure, journal, progress=progress)
    darks = shoot_darks(cam, new[-1:], journal, progress) if dark and new else []
    return {"battery": battery, "free": free, "new": new, "darks": darks}
