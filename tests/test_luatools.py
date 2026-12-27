"""Offline tests for the on-camera Lua tools (lua/) and extralytro/luatools.py.

The packed tools run under real Lua 5.1 (lupa.lua51) against tests/lua/mock_rfi.lua,
which raises "ASSERT" wherever the firmware would reboot the camera. Without lupa
only the lint and packing tests run.
Run with: python -I tests/test_luatools.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from extralytro import luatools  # noqa: E402

try:
    from lupa import lua51
except ImportError:          # the Python 3.15 venv can't build lupa yet
    lua51 = None

MOCK = open(os.path.join(HERE, "lua", "mock_rfi.lua"), encoding="utf-8").read()


def run_tool(name, settings=None, setup=""):
    """Run a packed tool; return (MOCK table, error or None)."""
    settings = dict(settings or {})
    settings.setdefault("log", "")
    lua = lua51.LuaRuntime(unpack_returned_tuples=True)
    lua.execute(MOCK)
    if setup:
        lua.execute(setup)
    src = luatools.pack(name, settings)
    err = None
    try:
        lua.execute(src)
    except lua51.LuaError as e:
        err = str(e)
    return lua.globals().MOCK, err


def masked_left(mock):
    return sum(v for v in mock.masked.values())


def needs_lua(fn):
    fn.needs_lua = True
    return fn


# --- lint / pack (no Lua needed) ---------------------------------------
def test_every_tool_packs_and_lints_clean():
    assert set(luatools.list_tools()) >= {"intervalometer", "focusbracket", "darkframes", "probe"}
    for name in luatools.list_tools():
        src = luatools.pack(name)
        assert luatools.lint(src) == [], name
        assert src.count("XLY_CONFIG") >= 2


def test_lint_rejects_unsafe_code():
    bad = {
        'rfi.monitor("rfireboot 1")': "MONITOR_ALLOWED",
        'rfi.monitor("rfilensconv")': "MONITOR_ALLOWED",
        'rfi.monitor("rfibat w 1")': "MONITOR_ALLOWED",
        'rfi.monitor("rfiwifimode off")': "MONITOR_ALLOWED",
        'rfi.monitor("del i:\\\\x")': "non-literal",
        "rfi.monitor(cmd)": "non-literal",
        "rfi.lens.offset(1.5)": "lens calibration",
        "rfi.capture.calibration(true)": "calibration",
        'xly.flag("calibration", true)': "calibration",
        'rfi.settings.setint("x", 1)': "settings",
        'rfi["monitor"]("rfireboot")': "hides calls",
    }
    for src, why in bad.items():
        problems = luatools.lint(src)
        assert problems and any(why in p for p in problems), (src, problems)
    assert luatools.lint('rfi.monitor("rficapture") -- rfi.monitor("rfireboot")') == []


def test_pack_rejects_bad_settings():
    for settings in ({"x y": 1}, {"log": 'a"b'}, {"count": float("nan")}):
        try:
            luatools.pack("intervalometer", settings)
        except (ValueError, TypeError):
            continue
        raise AssertionError(f"accepted {settings}")
    try:
        luatools.pack("../evil")
    except ValueError:
        pass
    else:
        raise AssertionError("accepted a path as a tool name")
    assert luatools.parse_setting("10") == 10 and luatools.parse_setting("0.5") == 0.5
    assert luatools.parse_setting("TRUE") is True and luatools.parse_setting("x") == "x"


# --- behaviour under the mock (needs lupa) -------------------------------
@needs_lua
def test_intervalometer_takes_every_shot_on_time():
    mock, err = run_tool("intervalometer", {"interval": 5, "count": 4})
    assert err is None, err
    shots = [mock.shots[i + 1].t for i in range(len(mock.shots))]
    assert len(shots) == 4
    gaps = [b - a for a, b in zip(shots, shots[1:])]
    assert all(abs(g - 5) < 0.2 for g in gaps), gaps
    assert list(mock.monitor.values()) == ["rficapture"] * 4
    assert masked_left(mock) == 0


@needs_lua
def test_intervalometer_menu_press_stops_it():
    setup = "MOCK.events = { {t = 112, btn = 3, act = 0} }"
    mock, err = run_tool("intervalometer", {"interval": 5, "count": 50}, setup)
    assert err is None, err
    assert 2 <= len(mock.shots) <= 4, len(mock.shots)
    assert masked_left(mock) == 0


@needs_lua
def test_intervalometer_stops_on_low_battery():
    mock, err = run_tool("intervalometer", {"count": 5, "min_battery": 90})
    assert err is None and len(mock.shots) == 0


@needs_lua
def test_wrong_setting_type_stops_before_anything_happens():
    mock, err = run_tool("intervalometer", {"interval": "fast"})
    assert err and "must be a number" in err
    assert len(mock.shots) == 0 and len(mock.monitor) == 0


@needs_lua
def test_focus_bracket_is_centred_and_restores_focus():
    mock, err = run_tool("focusbracket", {"count": 5, "step": 40})
    assert err is None, err
    focus = [mock.shots[i + 1].focus for i in range(len(mock.shots))]
    assert focus == [1120, 1160, 1200, 1240, 1280], focus
    assert mock.focus == 1200


@needs_lua
def test_focus_bracket_restores_focus_after_an_error():
    mock, err = run_tool("focusbracket", {"count": 5, "step": 40}, "MOCK.fail_capture_at = 3")
    assert err is None, err            # xly.run catches it and cleans up
    assert len(mock.shots) == 2 and mock.focus == 1200


@needs_lua
def test_focus_bracket_refuses_a_wide_span():
    mock, err = run_tool("focusbracket", {"count": 9, "step": 200})
    assert err is None and len(mock.shots) == 0 and mock.focus == 1200   # logged, refused


@needs_lua
def test_focus_bracket_explicit_positions_and_range():
    mock, err = run_tool("focusbracket", {"positions": "1180, 1200,1220", "min_pos": 1100,
                                          "max_pos": 1300})
    assert err is None, err
    assert [mock.shots[i + 1].focus for i in range(3)] == [1180, 1200, 1220]
    mock, err = run_tool("focusbracket", {"positions": "1180,1400", "min_pos": 1100,
                                          "max_pos": 1300})
    assert err is None and len(mock.shots) == 0 and mock.focus == 1200   # refused, restored
    mock, err = run_tool("focusbracket", {"positions": "1180,abc"})
    assert len(mock.shots) == 0 and mock.focus == 1200


@needs_lua
def test_usb_mode_brings_up_the_viewfinder_and_back():
    mock, err = run_tool("intervalometer", {"interval": 3, "count": 2, "usb": True})
    assert err is None, err
    cmds = list(mock.monitor.values())
    assert cmds[0] == "rfiusb 0" and cmds[-1] == "rfiusb 1" and cmds.count("rficapture") == 2
    mock, err = run_tool("focusbracket", {"count": 3, "usb": True}, "MOCK.fail_capture_at = 2")
    cmds = list(mock.monitor.values())
    assert cmds[-1] == "rfiusb 1" and mock.focus == 1200


def test_minify_keeps_strings_and_drops_comments():
    src = 'local a = "x -- y" -- comment\n\n  -- whole line\nprint(\'--\', a)  \n'
    assert luatools.minify(src) == "local a = \"x -- y\"\nprint('--', a)\n"
    assert len(luatools.pack("intervalometer")) < 0.75 * len(luatools.pack("intervalometer", compact=False))


def test_focus_positions_clamp_into_the_calibrated_range():
    assert luatools.focus_positions(600, 5, 20, 595, 700) == [595, 615, 635, 655, 675]
    assert luatools.focus_positions(700, 3, 10, 595, 700) == [680, 690, 700]
    try:
        luatools.focus_positions(650, 9, 50, 595, 700)
    except ValueError:
        pass
    else:
        raise AssertionError("an over-wide bracket was accepted")


def test_bundle_template_filled_matches_pack():
    import json
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        luatools.export_bundle(d)
        man = json.load(open(os.path.join(d, "tools.json"), encoding="utf-8"))
        assert {t["name"] for t in man["tools"]} == set(luatools.list_tools())
        settings = {"count": 7, "interval": 2.5, "log": "", "usb": True}
        tmpl = open(os.path.join(d, "intervalometer.lua.tmpl"), encoding="utf-8").read()
        cfg = ", ".join(f"{k} = {luatools.lua_value(v)}" for k, v in sorted(settings.items()))
        assert tmpl.replace(man["config_slot"], cfg) == luatools.pack("intervalometer", settings)
    info = luatools.tool_info("intervalometer")
    assert {"name": "interval", "default": 10, "type": "number",
            "help": "seconds between shot starts (>= 2)"} in info["settings"]


@needs_lua
def test_launch_arguments_override_packed_settings():
    cmd = luatools.launch_command("intervalometer", {"count": 3, "interval": 2.5})
    assert cmd == "rfilua2 i:/lua/intervalometer.lua count=3 interval=2.5"
    # what the firmware does with that line: rfi.argstr = "<everything after rfilua2>"
    line = cmd[len("rfilua2 "):]
    mock, err = run_tool("intervalometer", {"count": 9, "interval": 5},
                         f'rfi.argstr = "{line}"')
    assert err is None, err
    shots = [mock.shots[i + 1].t for i in range(len(mock.shots))]
    assert len(shots) == 3 and abs((shots[1] - shots[0]) - 2.5) < 0.2
    mock, err = run_tool("focusbracket", {}, 'rfi.argstr = "i:/lua/f.lua positions=1190,1210"')
    assert err is None and [mock.shots[i + 1].focus for i in range(2)] == [1190, 1210]


@needs_lua
def test_bad_launch_arguments_stop_before_anything_happens():
    for argstr in ("x.lua count=many", "x.lua bogus=1", "x.lua count", "x.lua usb=yes"):
        mock, err = run_tool("intervalometer", {}, f'rfi.argstr = "{argstr}"')
        assert err and len(mock.shots) == 0 and len(mock.monitor) == 0, argstr


def test_launch_command_refuses_unsafe_values():
    ok = luatools.launch_command("focusbracket", {"positions": "600,620", "usb": True, "settle": 0.5})
    assert ok == "rfilua2 i:/lua/focusbracket.lua positions=600,620 settle=0.5 usb=true"
    for bad in ({"log": 'a"b'}, {"log": "a b"}, {"log": "a\\b"}, {"log": ""},
                {"count": float("nan")}, {"Bad": 1}):
        try:
            luatools.launch_command("intervalometer", bad)
        except ValueError:
            continue
        raise AssertionError(f"accepted {bad}")


@needs_lua
def test_darkframes_sets_and_restores_the_flag():
    mock, err = run_tool("darkframes", {"count": 2, "delay": 1})
    assert err is None, err
    assert [mock.shots[i + 1].darkframe for i in range(2)] == [True, True]
    assert mock.flags.darkframe is False


@needs_lua
def test_probe_is_read_only_and_measures_ticks():
    mock, err = run_tool("probe")
    assert err is None, err
    assert len(mock.shots) == 0 and len(mock.monitor) == 0
    assert mock.focus == 1200 and mock.zoom == 40
    assert dict(mock.flags.items()) == {"saveraw": True, "darkframe": False, "calibration": False}


@needs_lua
def test_mock_asserts_like_the_firmware():
    lua = lua51.LuaRuntime()
    lua.execute(MOCK)
    for chunk in ("rfi.lens.focus('x')", "rfi.capture.darkframe(1)", "rfi.lens.zoom(1, 2)"):
        try:
            lua.execute(chunk)
        except lua51.LuaError as e:
            assert "ASSERT" in str(e)
        else:
            raise AssertionError(chunk)


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    ran = 0
    for fn in fns:
        if getattr(fn, "needs_lua", False) and lua51 is None:
            print("SKIP", fn.__name__, "(no lupa)")
            continue
        fn()
        ran += 1
        print("PASS", fn.__name__)
    print("\nall", ran, "tests passed")
