"""On-camera scripts panel and jobs (no hardware).
Run with: .venv/Scripts/python tests/test_oncamera.py
"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtWidgets import QApplication  # noqa: E402

from extralytro import lens, luatools  # noqa: E402
from studio import oncamera  # noqa: E402

APP = QApplication.instance() or QApplication([])
TABLE = lens.LensTable([860, 982], [[706, 760, 800], [595, 640, 680]])


class FakeCam:
    transport = "wifi"

    def __init__(self, zoom=982, focus=600):
        self.zoom, self.focus = zoom, focus

    def shell(self, cmd, **_):
        if cmd == "rfitamron ?":
            return f"Zoom at {self.zoom}\nFocus at {self.focus}\n"
        return ""


def test_panel_builds_a_form_for_every_tool():
    box = oncamera.OnCameraBox(lambda *a, **k: None, lambda *_: None, lambda: TABLE)
    for i in range(box.tool.count()):
        box.tool.setCurrentIndex(i)
        name = box.tool.currentData()
        shown = set(box.widgets)
        expected = {s["name"] for s in luatools.tool_info(name)["settings"]} - oncamera.HIDDEN
        assert shown == expected, (name, shown, expected)
        vals = box.values()
        luatools.pack(name, vals)          # every default the form gives must pack and lint


def test_focus_plan_uses_studio_spacing_and_calibrated_range():
    plan = oncamera.focus_plan(FakeCam(), TABLE, 4)
    pos = [int(p) for p in plan["positions"].split(",")]
    assert pos[0] == TABLE.infinity_focus(982) and pos[-1] == TABLE.focus_range(982)[1]
    assert plan["min_pos"] <= pos[0] and pos[-1] <= plan["max_pos"]


def test_run_job_fills_in_positions_and_lets_deploy_pick_the_upload():
    seen = {}

    def fake_deploy(cam, name, settings, **k):
        seen.update(name=name, settings=settings, **k)
        return "Starting Lua script"

    real = luatools.deploy
    luatools.deploy = fake_deploy
    try:
        oncamera.job_run_script(FakeCam(), "focusbracket", {"count": 3, "settle": 0.3}, TABLE)
    finally:
        luatools.deploy = real
    s = seen["settings"]
    assert "native" not in seen and seen["run"] is True     # deploy picks the upload
    assert len(s["positions"].split(",")) == 3 and "count" not in s
    assert s["log"] == "i:/lua/focusbracket.log"
    luatools.pack("focusbracket", s)


def test_run_job_reports_a_script_already_running():
    real = luatools.deploy
    luatools.deploy = lambda *a, **k: "Lua is already running."
    try:
        oncamera.job_run_script(FakeCam(), "probe", {})
    except RuntimeError as e:
        assert "still running" in str(e)
    else:
        raise AssertionError("no error")
    finally:
        luatools.deploy = real


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print("PASS", fn.__name__)
    print(f"\nall {len(fns)} on-camera tests passed")
