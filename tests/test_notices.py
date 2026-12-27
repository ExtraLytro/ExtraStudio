"""The licence notices the packaged app ships with (packaging/notices.py)."""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "packaging")]

import notices  # noqa: E402


def test_collects_a_text_for_every_component():
    with tempfile.TemporaryDirectory() as d:
        out = os.path.join(d, "licenses")
        entries = notices.collect(
            ["studio.app", "PySide6.QtCore", "imageio_ffmpeg._utils", "numpy", "PIL.Image", "os"],
            [("libusb-1.0.dll", ""), ("libssl-3.dll", "")], out, ROOT)
        with open(os.path.join(out, "THIRD_PARTY_NOTICES.txt"), encoding="utf-8") as f:
            text = f.read()
        for name in ("Qt and PySide6", "FFmpeg", "libusb", "OpenSSL", "numpy", "pillow", "Python"):
            assert f"\n{name}" in text, name
        for line in text.splitlines():
            if line.startswith("  ") and "://" not in line:         # a listed licence text
                assert os.path.getsize(os.path.join(out, line.strip())) > 200, line
        dests = {dest.replace(os.sep, "/") for dest, _ in entries}
        assert {"licenses/THIRD_PARTY_NOTICES.txt", "licenses/Qt/LGPL-3.0.txt",
                "licenses/FFmpeg/LICENSE", "licenses/libusb/LGPL-2.1.txt"} <= dests


def test_ffmpeg_source_link_matches_the_build():
    for version, link in (
            ("9.0.2-essentials_build-www.gyan.dev", "releases/ffmpeg-9.0.2.tar.xz"),
            ("n9.0.2-17-g2a571b6068-20260930", "FFmpeg/FFmpeg/tree/2a571b6068"),
            ("9.0", "releases/ffmpeg-9.0.tar.xz")):
        assert link in notices._ffmpeg_text(version), version


def test_stops_when_a_package_has_no_licence_text():
    real = notices.licence_files
    notices.licence_files = lambda dist: []
    try:
        with tempfile.TemporaryDirectory() as d:
            notices.collect(["numpy"], [], os.path.join(d, "licenses"), ROOT)
    except SystemExit as e:
        assert "numpy" in str(e)
    else:
        raise AssertionError("the build should have stopped")
    finally:
        notices.licence_files = real


if __name__ == "__main__":
    test_collects_a_text_for_every_component()
    test_ffmpeg_source_link_matches_the_build()
    test_stops_when_a_package_has_no_licence_text()
    print("notices tests done")
