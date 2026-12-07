"""Time-lapse scheduler tests (fake clock, stubbed camera; no hardware needed).

    .venv/Scripts/python tests/test_timelapse.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from studio import timelapse as T  # noqa: E402


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def run(tl, clock, shot_seconds, results=None):
    """Drive a plan like the Camera tab does; returns the start times (relative)."""
    starts = []
    results = list(results or [])
    tl.begin()
    while not tl.stopped:
        clock.t += tl.wait()
        starts.append(clock.t - tl.start)
        tl.frame_started()
        clock.t += shot_seconds
        ok = results.pop(0) if results else True
        tl.frame_done(1 if ok else 0, None if ok else "boom")
    return starts


def test_on_schedule():
    c = Clock()
    tl = T.Timelapse(30, count=4, clock=c)
    assert run(tl, c, shot_seconds=10) == [0, 30, 60, 90]
    assert tl.taken == 4 and tl.stopped == "done"


def test_slow_frames_skip_slots_without_bursts():
    c = Clock()
    tl = T.Timelapse(15, count=4, clock=c)
    starts = run(tl, c, shot_seconds=40)
    # each frame overruns ~2.7 slots: next one starts at once, no catch-up burst
    assert starts == [0, 40, 80, 120], starts
    assert tl.taken == 4                     # the count is frames, not slots


def test_stops_after_repeated_failures():
    c = Clock()
    tl = T.Timelapse(60, count=0, clock=c)
    run(tl, c, 5, results=[True, False, True, False, False, False])
    assert tl.taken == 2 and "3 frames in a row failed" in tl.stopped


def test_wait_while_busy_or_stopped():
    c = Clock()
    tl = T.Timelapse(60, clock=c)
    assert tl.wait() == float("inf")         # not begun
    tl.begin()
    assert tl.wait() == 0
    tl.frame_started()
    assert tl.wait() == float("inf")
    tl.frame_done(1)
    assert tl.wait() == 60
    tl.stop("user")
    assert tl.wait() == float("inf") and tl.stopped == "user"
    tl.stop("later")
    assert tl.stopped == "user"              # first reason wins


def test_camera_checks():
    tl = T.Timelapse(60)
    assert tl.check_camera({"percent": 50.0}, 5_000_000_000) is None
    assert tl.check_camera({"percent": 60.0}, 50_000_000).startswith("camera storage")
    tl2 = T.Timelapse(60)
    assert "battery" in tl2.check_camera({"percent": 8.0, "charging": False}, None)
    assert T.Timelapse(60).check_camera({"percent": 8.0, "charging": True}, None) is None


def test_job_frame_checks_before_shooting():
    from studio import camera_tab
    from extralytro import camops
    shots = []
    real = (camera_tab.job_shoot, camops.battery_status, camops.storage_free)
    try:
        camera_tab.job_shoot = lambda cam, exp, journal, progress=None: shots.append(1) or ["IMG"]
        camops.storage_free = lambda cam: 4_000_000_000
        camops.battery_status = lambda cam: {"percent": 5.0, "charging": False}
        r = T.job_frame(object(), progress=print)
        assert r["new"] is None and not shots
        camops.battery_status = lambda cam: {"percent": 70.0}
        r = T.job_frame(object(), progress=print)
        assert r["new"] == ["IMG"] and shots == [1] and r["free"] == 4_000_000_000
    finally:
        camera_tab.job_shoot, camops.battery_status, camops.storage_free = real


def test_labels_and_meta():
    tl = T.Timelapse(120, count=30)
    assert tl.describe() == "every 2 min, 30 frames (~58 min)"
    assert T.Timelapse(15).describe() == "every 15 s, until stopped"
    m = tl.frame_meta(4)["timelapse"]
    assert m["index"] == 4 and m["interval"] == 120 and m["count"] == 30 and m["id"]


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print("ok", fn.__name__)
    print(f"all {len(fns)} timelapse tests passed")
