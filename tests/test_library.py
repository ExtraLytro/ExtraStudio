"""Library tests for camera names the F01 reuses (no hardware).

The camera hands out IMG numbers again after photos are deleted. Found on
2026-12-08: importing a new 103PHOTO/IMG_0004 into the item of an older
IMG_0004 kept the old RAW (same size) and overwrote the old .TXT.

    .venv/Scripts/python tests/test_library.py
"""
import json
import os
import sys
import tempfile
import zlib

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from extralytro import camops  # noqa: E402
from studio import camera_tab as CT  # noqa: E402
from studio.library import Library  # noqa: E402

SERIAL = "A1"


def _txt(when):
    md = {"devices": {"clock": {"zuluTime": when},
                      "shutter": {"frameExposureDuration": 0.016},
                      "sensor": {"iso": 400}},
          "image": {"darkFrame": False}, "camera": {"model": "F01"}}
    return json.dumps({"master": {"picture": {"frameArray": [{"frame": {
        "metadata": md, "privateMetadata": {"camera": {"serialNumber": SERIAL}}}}]}}}).encode()


def _photo(when, raw=b"R"):
    """A camera photo's files: the RAW is always the same size, the rest differ.
    (Not hash(): it changes every run, and now and then gave two photos one size.)"""
    t = _txt(when)
    return {"RAW": raw * 64, "TXT": t, "JPG": b"J" * (100 + len(when) + zlib.crc32(when.encode()) % 50)}


class FakeCam:
    """The camera's files for one folder, by name."""

    def __init__(self, photos):
        self.photos = photos              # stem -> {ext: bytes}
        self.deleted = []

    def cap(self, stem):
        return camops.Capture("103PHOTO", stem, {e: len(b) for e, b in self.photos[stem].items()})

    def download_file(self, path):
        stem, ext = path.rsplit("\\", 1)[-1].split(".")   # camera paths use backslashes
        return self.photos[stem][ext]

    def shell(self, cmd, **_):
        assert cmd.startswith("del "), cmd
        self.deleted.append(cmd[4:])
        return ""


def _import(lib, cam, stem):
    (cap, bad), = CT.job_import(cam, [cam.cap(stem)], lib, SERIAL, progress=lambda *_: None)
    assert bad == []
    return cap


def test_reused_name_gets_its_own_item():
    with tempfile.TemporaryDirectory() as root:
        lib = Library(root)
        old = _photo("2026-12-07T20:18:32.000Z")
        cam = FakeCam({"IMG_0004": old})
        _import(lib, cam, "IMG_0004")
        first = lib.item_dir(SERIAL, "103PHOTO", "IMG_0004")
        # the old photo is deleted on the camera and the name comes back
        new = _photo("2026-12-08T06:42:34.000Z", raw=b"N")
        cam.photos["IMG_0004"] = new
        assert lib.holding(SERIAL, cam.cap("IMG_0004")) is None     # "not imported"
        _import(lib, cam, "IMG_0004")
        second = first + "~20261208T064234"
        for d, files in ((first, old), (second, new)):
            for ext, data in files.items():
                with open(os.path.join(d, f"IMG_0004.{ext}"), "rb") as f:
                    assert f.read() == data, (d, ext)                # nothing mixed
        assert lib.holding(SERIAL, cam.cap("IMG_0004")) == second
        assert lib.find(SERIAL, "103PHOTO", "IMG_0004").path == second   # newest
        assert len(lib.items()) == 2
        # importing it again changes nothing
        _import(lib, cam, "IMG_0004")
        assert len(lib.items()) == 2


def test_interrupted_import_resumes_in_its_own_item():
    with tempfile.TemporaryDirectory() as root:
        lib = Library(root)
        cam = FakeCam({"IMG_0007": _photo("2026-12-08T07:00:00.000Z")})
        cap = cam.cap("IMG_0007")
        d = lib.item_dir(SERIAL, "103PHOTO", "IMG_0007")
        os.makedirs(d)
        with open(os.path.join(d, "IMG_0007.TXT"), "wb") as f:    # stopped after the TXT
            f.write(cam.photos["IMG_0007"]["TXT"])
        assert lib.dir_for_capture(SERIAL, cap, cam.photos["IMG_0007"]["TXT"]) == d
        _import(lib, cam, "IMG_0007")
        assert lib.capture_dirs(SERIAL, "103PHOTO", "IMG_0007") == [d]
        assert lib.holding(SERIAL, cap) == d


def test_same_name_photos_without_txt_split_by_size():
    with tempfile.TemporaryDirectory() as root:
        lib = Library(root)
        d = lib.item_dir(SERIAL, "103PHOTO", "IMG_0009")
        os.makedirs(d)
        with open(os.path.join(d, "IMG_0009.JPG"), "wb") as f:
            f.write(b"J" * 10)
        other = camops.Capture("103PHOTO", "IMG_0009", {"JPG": 11})
        assert lib.dir_for_capture(SERIAL, other).startswith(d + "~")
        same = camops.Capture("103PHOTO", "IMG_0009", {"JPG": 10})
        assert lib.dir_for_capture(SERIAL, same) == d


def test_delete_refuses_a_different_photo_with_the_same_name_and_sizes():
    with tempfile.TemporaryDirectory() as root:
        lib = Library(root)
        cam = FakeCam({"IMG_0005": _photo("2026-12-07T20:18:37.000Z")})
        _import(lib, cam, "IMG_0005")
        # a new photo whose every file has the old sizes (unlikely, but possible)
        t = bytearray(cam.photos["IMG_0005"]["TXT"])
        t[t.index(b"07T") + 1] = ord("9")   # 07 -> 09: same length, different content
        cam.photos["IMG_0005"] = dict(cam.photos["IMG_0005"], TXT=bytes(t))
        (cap, err), = CT.job_delete(cam, [cam.cap("IMG_0005")], lib, SERIAL,
                                    progress=lambda *_: None)
        assert err and "different photo" in err and cam.deleted == []
        # the real one is deleted
        cam.photos["IMG_0006"] = _photo("2026-12-08T06:47:25.000Z")
        _import(lib, cam, "IMG_0006")
        (cap, err), = CT.job_delete(cam, [cam.cap("IMG_0006")], lib, SERIAL,
                                    progress=lambda *_: None)
        assert err is None and len(cam.deleted) == 3


def test_capture_dirs_ignore_merges_of_a_reused_name():
    with tempfile.TemporaryDirectory() as root:
        lib = Library(root)
        base = lib.item_dir(SERIAL, "103PHOTO", "IMG_0004")
        for d in (base, base + "~20261208T064234", base + "~20261208T064234_FOCUS",
                  base + "_FOCUS", base + "~20261208T064234-2"):
            os.makedirs(d)
        assert lib.capture_dirs(SERIAL, "103PHOTO", "IMG_0004") == [
            base, base + "~20261208T064234", base + "~20261208T064234-2"]


def test_merge_folder_follows_its_reference_item():
    from studio.library import Item, _merged_dir
    with tempfile.TemporaryDirectory() as root:
        lib = Library(root)
        base = lib.item_dir(SERIAL, "103PHOTO", "IMG_0004")
        assert _merged_dir(Item(base), "_FOCUS") == base + "_FOCUS"
        assert _merged_dir(Item(base + "~20261208T064234"), "_HDR") == \
            base + "~20261208T064234_HDR"


def test_backup_folder_import_keeps_reused_names_apart():
    with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as src:
        lib = Library(root)
        for n, when in enumerate(("2026-12-07T20:18:32.000Z", "2026-12-08T06:42:34.000Z")):
            sd = os.path.join(src, str(n))
            os.makedirs(sd)
            for ext, data in _photo(when, raw=b"RN"[n:n + 1]).items():
                with open(os.path.join(sd, f"IMG_0004.{ext}"), "wb") as f:
                    f.write(data)
            lib.import_capture_folder(sd, "IMG_0004", SERIAL, "103PHOTO")
        dirs = lib.capture_dirs(SERIAL, "103PHOTO", "IMG_0004")
        assert len(dirs) == 2
        raws = {open(os.path.join(d, "IMG_0004.RAW"), "rb").read()[:1] for d in dirs}
        assert raws == {b"R", b"N"}


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print("ok", fn.__name__)
    print(f"all {len(fns)} library tests passed")
