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
        assert r["darks"] == []
    finally:
        camera_tab.job_shoot, camops.battery_status, camops.storage_free = real


def test_job_frame_dark_after_the_frame():
    """With dark frames on, each frame gets its own, shot right after it; the
    dark is returned apart from the frame so it isn't counted as one."""
    from studio import camera_tab
    from extralytro import camops
    calls = []
    real = (camera_tab.job_shoot, camera_tab.shoot_darks)
    try:
        camera_tab.job_shoot = lambda cam, exp, journal, progress=None: calls.append("shoot") or ["IMG1"]
        camera_tab.shoot_darks = (lambda cam, photos, journal=None, progress=None:
                                  calls.append(("dark", photos)) or [("DARK", "103PHOTO/IMG_0001")])
        r = T.job_frame(object(), check=False, dark=True, progress=print)
        assert calls == ["shoot", ("dark", ["IMG1"])]
        assert r["new"] == ["IMG1"] and r["darks"] == [("DARK", "103PHOTO/IMG_0001")]
        calls.clear()
        r = T.job_frame(object(), check=False, progress=print)
        assert calls == ["shoot"] and r["darks"] == []
    finally:
        camera_tab.job_shoot, camera_tab.shoot_darks = real


def test_labels_and_meta():
    tl = T.Timelapse(120, count=30)
    assert tl.describe() == "every 2 min, 30 frames (~58 min)"
    assert T.Timelapse(15).describe() == "every 15 s, until stopped"
    m = tl.frame_meta(4)["timelapse"]
    assert m["index"] == 4 and m["interval"] == 120 and m["count"] == 30 and m["id"]


def test_deflicker_follows_trend_not_flicker():
    import numpy as np
    from studio import exports
    trend = np.linspace(1.0, 4.0, 11)                 # light fading: gain rises
    noisy = trend * np.where(np.arange(11) % 2, 1.25, 0.8)
    out = exports.deflicker(noisy)
    assert np.all(np.abs(np.log(out / trend)) < np.abs(np.log(noisy / trend)).max())
    assert out[-1] > 2.5 * out[0]                     # the trend survives
    assert np.allclose(exports.deflicker([2.0, 2.0, 2.0]), 2.0)


class _Item:
    def __init__(self, path, meta, date="2026-12-07T10:00:00", kind="raw"):
        self.path, self.meta, self.date, self.kind = path, meta, date, kind
        self.raw, self.txt, self.name, self.stem = path + ".RAW", None, path, path
        self.cache_dir = None

    def edits(self):
        return {"v": 2, "view": {"slope": 0.5, "aperture": 9}, "edits": {"sharpen": 0}}


def test_frame_order_and_set():
    from studio import exports, library
    a = _Item("a", {"serial": "S", "timelapse": {"id": "t1", "index": 2}})
    b = _Item("b", {"serial": "S", "timelapse": {"id": "t1", "index": 0}})
    c = _Item("c", {"serial": "S", "timelapse": {"id": "t1", "index": 1}})
    other = _Item("d", {"serial": "S", "timelapse": {"id": "t2", "index": 0}})
    plain = _Item("e", {"serial": "S"})
    assert [i.path for i in exports.frame_order([a, b, c])] == ["b", "c", "a"]
    lib = library.Library.__new__(library.Library)
    lib.items = lambda: [a, b, c, other, plain]
    got = {i.path for i in lib.timelapse_set([c])}
    assert got == {"a", "b", "c"}, got                # the whole run from one frame
    assert {i.path for i in lib.timelapse_set([plain, other])} == {"e", "d"}


def test_timelapse_video_from_synthetic_fields():
    import tempfile
    import imageio.v2 as imageio
    from studio import exports
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from test_studio import _synthetic_lf
    items = [_Item(f"f{i}", {"timelapse": {"id": "t", "index": i}}) for i in range(4)]
    out = os.path.join(tempfile.mkdtemp(), "tl.mp4")
    exports.timelapse_video(items, out, fps=5, load=lambda it: _synthetic_lf())
    r = imageio.get_reader(out)
    first = r.get_data(0)
    n = r.count_frames()        # (iterating the reader never ends on tiny clips)
    r.close()
    assert n == 4 and first.shape[0] >= 70 and first.shape[2] == 3, (n, first.shape)


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print("ok", fn.__name__)
    print(f"all {len(fns)} timelapse tests passed")
