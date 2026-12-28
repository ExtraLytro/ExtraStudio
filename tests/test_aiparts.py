"""Offline tests for the AI parts: detection, package choice, downloads, install, removal.

    .venv/Scripts/python tests/test_aiparts.py
"""
import contextlib
import hashlib
import http.server
import io
import json
import os
import re
import sys
import tarfile
import tempfile
import threading
import urllib.error
import urllib.request
import zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from extralytro import aiparts as A  # noqa: E402

PY = "%d.%d" % sys.version_info[:2]


def hw(system="win32", machine="amd64", nvidia=False, cap=None, driver=None, gpus=(),
       amd=None, intel=False):
    return {"system": system, "machine": machine, "nvidia": nvidia, "cuda_cap": cap,
            "driver": driver, "gpus": list(gpus), "amd": amd, "intel": intel}


def wheel(files):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        for n, data in files.items():
            z.writestr(n, data)
    return b.getvalue()


WHEELS = {
    "aa": wheel({"aa_ep/__init__.py": "X = 1\n", "aa_ep/big.bin": os.urandom(3 << 20),
                 "aa_ep/static.lib": b"l" * 999, "aa-1.data/scripts/run": "no",
                 "aa-1.data/purelib/aa_pure.py": "Y = 2\n", "torch/include/a.h": "no"}),
    "bb": wheel({"bb_ep.py": "Z = 3\n"}),
}


def manifest(base="http://test.invalid", wheels=WHEELS, python=PY):
    pk = [{"name": n, "version": "1", "file": f"{n}-1-py3-none-any.whl",
           "url": f"{base}/{n}-1-py3-none-any.whl", "size": len(b),
           "sha256": hashlib.sha256(b).hexdigest(), "unpacked": 4 << 20}
          for n, b in wheels.items()]
    return {"python": python, "targets": {"win-xpu": pk, "win-cpu": pk[:1]}}


class Resp(io.BytesIO):
    status = 200


class Net:
    """A fake server. `faults` are used up one per request: an exception to raise, an
    int (close the connection after that many bytes), or bytes to send instead."""

    def __init__(self, *faults, ranges=True):
        self.faults, self.ranges, self.log = list(faults), ranges, []

    def __call__(self, req):
        name = req.full_url.rsplit("/", 1)[1][:2]
        rng = req.get_header("Range")
        self.log.append((name, rng))
        data, start = WHEELS[name], 0
        if rng and self.ranges:
            start = int(re.match(r"bytes=(\d+)-", rng)[1])
        fault = self.faults.pop(0) if self.faults else None
        if isinstance(fault, Exception):
            raise fault
        if isinstance(fault, bytes):
            data = fault
        r = Resp(data[start:start + fault] if isinstance(fault, int) else data[start:])
        r.status = 206 if start else 200
        return r


def fake_test(folder, check):
    return {"ok": True, "device": "Fake GPU", "gpu": True}


def install(root, net, target="win-xpu", **k):
    k.setdefault("tester", fake_test)
    k.setdefault("manifest", manifest())
    return A.install(root, target, opener=net, **k)


@contextlib.contextmanager
def quick():
    """No waiting between download attempts."""
    old = A.download.__defaults__
    A.download.__defaults__ = tuple(old[:-1]) + (lambda s: None,)
    try:
        yield
    finally:
        A.download.__defaults__ = old


def fails(fn, text, kind=A.PartsError):
    try:
        fn()
    except kind as e:
        assert text.lower() in str(e).lower(), e
        return
    raise AssertionError(f"no {kind.__name__}")


# -- detection and choice ----------------------------------------------------

def test_choice():
    C = A.choose_target
    new = dict(nvidia=True, driver=595)
    assert C(hw(amd="gfx1201")) == "win-rocm-gfx1201"
    assert C(hw("linux", "x86_64", amd="gfx1100")) == "linux-rocm-gfx1100"
    assert C(hw(intel=True)) == "win-xpu"
    assert C(hw("linux", "x86_64", intel=True)) == "linux-xpu"
    assert C(hw(cap=7.5, **new)) == C(hw(cap=8.6, **new)) == C(hw(cap=12.0, **new)) == "win-cuda"
    assert C(hw(cap=6.1, **new)) == "win-cuda126"                 # GTX 10
    assert C(hw(nvidia=True, cap=8.6, driver=566)) == "win-cuda126"      # old driver
    assert C(hw(nvidia=True)) == "win-cuda126"                    # so old it reports nothing
    assert C(hw(nvidia=True, cap=12.0, driver=572)) == "win-cuda"        # no older set fits
    assert C(hw("linux", "x86_64", cap=13.0, **new)) == "linux-cpu"      # not out yet
    assert C(hw(cap=3.5, **new)) == "win-cpu"
    assert C(hw()) == C(hw(gpus=["Intel(R) UHD Graphics"])) == "win-cpu"
    assert C(hw("linux", "x86_64")) == "linux-cpu"
    assert C(hw("darwin", "arm64")) == "mac-mps"
    for h in (hw("darwin", "x86_64"), hw("linux", "aarch64"), hw("win32", "arm64")):
        assert C(h) is None and A.available_targets(h) == []
    assert A.available_targets(hw(cap=8.6, amd="gfx1036", **new)) == [
        "win-cuda", "win-rocm-gfx1036", "win-cpu"]
    # the packaged app only offers what it can download
    m = {"targets": {"linux-cpu": [{"name": "torch"}]}}
    assert A.offered_targets(hw("linux", "x86_64", intel=True), m) == ["linux-cpu"]


def test_packages_per_chip():
    m = {"targets": {"win-rocm": [{"name": "torch"}, {"name": "a", "gpus": ["gfx1200", "gfx1201"]},
                                  {"name": "b", "gpus": ["gfx1100"]}]}}

    def names(t):
        return [p["name"] for p in A.packages(m, t)]
    assert names("win-rocm-gfx1201") == ["torch", "a"] and names("win-rocm-gfx1100") == ["torch", "b"]
    assert names("win-directml") == []                 # a set from an earlier version
    assert A.backend("win-rocm-gfx1201") == "rocm" and A.backend("win-cpu") == "cpu"


def test_setup_choice():
    """setup.bat / setup.sh pick the back-end the packaged app would."""
    sys.path.insert(0, os.path.join(os.path.dirname(A.MANIFEST), "..", "tools"))
    import install_deps as D
    rtx = hw(nvidia=True, cap=8.9, driver=595)
    assert D.choose_backend(rtx) == "cuda" and D.choose_backend(rtx, cpu=True) == "cpu"
    amd = hw(amd="gfx1201")
    assert D.choose_backend(amd) == "rocm"
    assert D.torch_args("rocm", amd)[0] == f"torch[device-gfx1201]==2.15.0+rocm{A.ROCM}"
    assert D.torch_args("rocm", amd)[-1] == A.ROCM_INDEX
    assert D.torch_args("cuda126", rtx)[0] == A.TORCH_126
    assert D.torch_args("mps", amd) == [A.TORCH, A.VISION]
    assert D.choose_backend(hw()) == D.choose_backend(hw("linux", "aarch64")) == "cpu"
    assert D.choose_backend(hw("darwin", "arm64")) == "mps"
    # an earlier setup's build has to go when it's for other hardware
    for version, want in (("2.4.1+cu124", "cuda"), ("2.4.1+cu124", "rocm"), ("2.4.1", "rocm"),
                          ("2.15.0+cpu", "cuda"), ("2.15.0+cu132", "cuda126"),
                          ("2.15.0+xpu", "cpu"), ("2.15.0+cu132", "cpu")):
        assert D.wrong_build(version, want), (version, want)
    for version, want in (("2.15.0+cu132", "cuda"), ("2.14.1+cu126", "cuda126"),
                          (f"2.15.0+rocm{A.ROCM}", "rocm"), ("2.15.0+xpu", "xpu"),
                          ("2.15.0+cpu", "cpu"), ("2.15.0", "mps"), (None, "cuda")):
        assert not D.wrong_build(version, want), (version, want)


CLINFO = """  Device Type:\t\t\t\t CL_DEVICE_TYPE_GPU
  Board name:\t\t\t\t AMD Radeon 780M Graphics
  Name:\t\t\t\t\t gfx1103
  Name:\t\t\t\t\t gfx1102
"""


def test_detection():
    old = A._run, A.shutil.which, A.sys.platform

    class R:
        def __init__(self, out, code=0):
            self.stdout, self.returncode = out, code

    def tools(cmd, t):
        if "clinfo" in cmd[0]:
            return R(CLINFO)
        if "nvidia-smi" in cmd[0]:
            return R("6.1\n8.9\n" if "--query-gpu=compute_cap" in cmd else
                     "595.12\n" if "--query-gpu=driver_version" in cmd else "GPU\n")
        return R("AMD Radeon RX 7700S\n\nIntel(R) Arc(TM) B580 Graphics\n")
    try:
        A.sys.platform = "win32"
        A.shutil.which = lambda n: None
        A._run = tools
        d = A.detect()
        assert d["gpus"] == ["AMD Radeon RX 7700S", "Intel(R) Arc(TM) B580 Graphics"]
        assert not d["nvidia"] and d["intel"]
        assert d["amd"] == "gfx1102"                     # the card, not the built-in graphics
        A.shutil.which = lambda n: "nvidia-smi"
        d = A.detect()
        assert d["nvidia"] and d["cuda_cap"] == 8.9 and d["driver"] == 595
        A._run = lambda cmd, t: R("", 9)                 # driver tool there, no card
        d = A.detect()
        assert not d["nvidia"] and d["amd"] is None and not d["intel"]

        def boom(cmd, t):
            raise OSError("no")
        A._run = boom
        d = A.detect()
        assert not d["nvidia"] and d["gpus"] == [] and d["amd"] is None
    finally:
        A._run, A.shutil.which, A.sys.platform = old
    assert not A.has_intel_arc(["Intel(R) UHD Graphics 770"]) or sys.platform != "win32"
    assert A.rocm_gpu(["gfx1036"]) is None and A.rocm_gpu([]) is None


def test_detection_linux():
    old = A.KFD, A.DRM, A.sys.platform
    with tempfile.TemporaryDirectory() as d:
        def put(name, text):
            os.makedirs(os.path.dirname(os.path.join(d, name)), exist_ok=True)
            with open(os.path.join(d, name), "w") as f:
                f.write(text)
        for i, n in enumerate((0, 100306, 90010, 120001)):
            put(f"kfd/{i}/properties", f"simd_count 1\ngfx_target_version {n}\n")
        put("drm/card0/vendor", "0x8086\n")
        put("drm/card0/device", "0xa780\n")               # UHD 770
        try:
            A.sys.platform = "linux"
            A.KFD, A.DRM = os.path.join(d, "kfd/*/properties"), os.path.join(d, "drm/card*/vendor")
            assert A.amd_chips() == ["gfx1036", "gfx90a", "gfx1201"]
            assert A.rocm_gpu(A.amd_chips()) == "gfx1201"
            assert not A.has_intel_arc([])
            put("drm/card1/vendor", "0x8086\n")
            put("drm/card1/device", "0xe20b\n")           # Arc B580
            assert A.has_intel_arc([])
        finally:
            A.KFD, A.DRM, A.sys.platform = old


def test_real_manifest():
    m = A.load_manifest()
    assert m["python"] == "3.12"
    assert set(m["targets"]) == {"win-cuda", "win-cuda126", "win-rocm", "win-xpu", "win-cpu",
                                 "linux-cuda", "linux-cuda126", "linux-rocm", "linux-cpu",
                                 "mac-mps"}
    builds = {"cuda": "+cu132", "cuda126": "+cu126", "rocm": f"+rocm{A.ROCM}", "xpu": "+xpu"}
    for t, pkgs in m["targets"].items():
        names = [p["name"] for p in pkgs]
        assert len(set(names)) == len(names)
        # the app brings its own numpy and Pillow; a second copy would clash
        assert not {"numpy", "pillow", "pyside6"} & set(names), t
        assert {"torch", "torchvision", "transformers", "einops"} <= set(names)
        torch = next(p for p in pkgs if p["name"] == "torch")
        pin = A.TORCH_126 if t.endswith("cuda126") else A.TORCH
        assert torch["version"].split("+")[0] == pin.split("==")[1]
        assert tuple(map(int, torch["version"].split("+")[0].split("."))) >= (2, 13)
        want = builds.get(A.backend(t))
        assert torch["version"].endswith(want) if want else "+cu" not in torch["version"], t
        for p in pkgs:
            assert re.fullmatch(r"[0-9a-f]{64}", p["sha256"]) and p["size"] > 0 < p["unpacked"]
            assert re.match(r"https://(files\.pythonhosted\.org|download\.pytorch\.org"
                            r"|stable\.repo\.amd\.com)/", p["url"])
            assert "/" not in p["file"]
            assert p["file"].endswith(".whl") or p["name"] == "rocm"
            if p["file"].endswith(".whl") and "none-any" not in p["file"]:
                assert {"win": "win_amd64", "lin": "x86_64", "mac": "macosx"}[t[:3]] in p["file"]
        if A.backend(t) == "rocm":
            for g in A.ROCM_GPUS:
                one = {p["name"] for p in A.packages(m, f"{t}-{g}")}
                assert {f"{k}-device-{g}" for k in ("amd-torch", "amd-torchvision",
                                                    "rocm-sdk")} <= one


# -- install -----------------------------------------------------------------

def test_install_and_remove():
    seen = []
    with tempfile.TemporaryDirectory() as root:
        assert A.installed(root) is None and A.activate(root) is None
        info = install(root, Net(), progress=lambda f, t: seen.append(f))
        assert seen == sorted(seen) and seen[-1] <= 1
        d = info["folder"]
        assert os.path.exists(os.path.join(d, "aa_ep", "big.bin"))
        assert os.path.exists(os.path.join(d, "aa_pure.py"))
        for left_out in ("aa_ep/static.lib", "torch", "aa-1.data", "run"):
            assert not os.path.exists(os.path.join(d, left_out)), left_out
        assert sorted(os.listdir(root)) == [os.path.basename(d)]      # nothing left over
        assert A.installed(root)["device"] == "Fake GPU"
        path = list(sys.path)
        try:
            assert A.activate(root)["target"] == "win-xpu"
            A.activate(root)
            assert sys.path == path + [d]                             # last, and once
            import aa_ep
            assert aa_ep.X == 1
        finally:
            sys.path[:] = path
            sys.modules.pop("aa_ep", None)
        assert A.remove(root) and A.installed(root) is None and os.listdir(root) == []


def test_switch_and_other_python():
    with tempfile.TemporaryDirectory() as root:
        a = install(root, Net())
        b = install(root, Net(), target="win-cpu")
        assert A.installed(root)["folder"] == b["folder"] and not os.path.exists(a["folder"])
        p = os.path.join(b["folder"], A.INFO)
        info = json.load(open(p))
        json.dump({**info, "python": "3.1"}, open(p, "w"))
        assert A.installed(root) is None                  # built for another Python
        fails(lambda: install(root, Net(), manifest=manifest(python="3.1")), "Python 3.1")


def test_remove_while_loaded():
    with tempfile.TemporaryDirectory() as root:
        d = install(root, Net())["folder"]
        old = A.loaded_from
        A.loaded_from = lambda: d
        try:
            assert not A.needs_restart({"folder": d})
            assert A.remove(root) is False
            assert A.installed(root) is None and os.path.exists(d)
            new = install(root, Net())                    # again, without a restart
            assert A.needs_restart(new) and A.installed(root)["folder"] == new["folder"]
        finally:
            A.loaded_from = old
        A.cleanup(root)                                   # the next start
        assert not os.path.exists(d) and os.path.exists(new["folder"])
        half = os.path.join(root, "parts-win-cpu-x-1")    # app closed during that delete
        os.makedirs(os.path.join(half, "torch"))
        A.cleanup(root)
        assert not os.path.exists(half) and os.path.exists(new["folder"])


# -- failures ----------------------------------------------------------------

def test_resume_after_drop():
    net = Net(1 << 20)                                    # drops after 1 MB
    with tempfile.TemporaryDirectory() as root, quick():
        install(root, net)
        assert net.log == [("aa", None), ("aa", f"bytes={1 << 20}-"), ("bb", None)]


def test_server_without_ranges():
    net = Net(1 << 20, ranges=False)
    with tempfile.TemporaryDirectory() as root, quick():
        assert install(root, net)


def test_offline_then_retry():
    off = [urllib.error.URLError("offline")] * 4
    with tempfile.TemporaryDirectory() as root, quick():
        fails(lambda: install(root, Net(None, *off)), "couldn't download bb")
        assert A.installed(root) is None and not os.path.exists(os.path.join(root, "staging"))
        pk = manifest()["targets"]["win-xpu"]
        assert A.remaining_download(root, pk) == pk[1]["size"]
        net = Net()
        install(root, net)
        assert net.log == [("bb", None)]                  # aa wasn't fetched again


def test_missing_file_is_not_retried():
    net = Net(urllib.error.HTTPError("u", 404, "Not Found", {}, None))
    with tempfile.TemporaryDirectory() as root, quick():
        fails(lambda: install(root, net), "404")
        assert len(net.log) == 1


def test_bad_hash():
    bad = bytes(len(WHEELS["aa"]))
    with tempfile.TemporaryDirectory() as root, quick():
        fails(lambda: install(root, Net(bad, bad)), "checksum")
        assert os.listdir(os.path.join(root, "downloads")) == [] and not A.installed(root)
        assert install(root, Net(bad))                    # one bad copy: fetched again
    with tempfile.TemporaryDirectory() as root, quick():  # damaged after the download
        fails(lambda: install(root, Net(None, *[urllib.error.URLError("x")] * 4)), "bb")
        dl = os.path.join(root, "downloads")
        with open(os.path.join(dl, os.listdir(dl)[0]), "r+b") as f:
            f.write(b"damage")
        net = Net()
        assert install(root, net) and [n for n, _ in net.log] == ["aa", "bb"]


def test_cancel():
    with tempfile.TemporaryDirectory() as root:
        seen = []
        fails(lambda: install(root, Net(), progress=lambda f, t: seen.append(f),
                              cancelled=lambda: len(seen) >= 2), "", A.Cancelled)
        assert A.installed(root) is None
        net = Net()
        install(root, net)
        assert net.log[0][1] and net.log[0][1] != "bytes=0-"      # continued


def test_keeps_old_install_when_new_fails():
    def broken(folder, check):
        raise A.PartsError("doesn't work")
    with tempfile.TemporaryDirectory() as root:
        a = install(root, Net())
        fails(lambda: install(root, Net(), target="win-cpu", tester=broken), "doesn't work")
        assert A.installed(root)["folder"] == a["folder"]


def test_disk_full():
    old = A.shutil.disk_usage
    A.shutil.disk_usage = lambda p: type("U", (), {"free": 1000})
    try:
        with tempfile.TemporaryDirectory() as root:
            net = Net()
            fails(lambda: install(root, net), "disk space")
            assert net.log == []
    finally:
        A.shutil.disk_usage = old


def test_unsafe_paths():
    for name in ("../evil.py", "/evil.py", "C:/evil.py", "a/../../evil.py",
                 "x.data/purelib/../../evil.py"):
        z = zipfile.ZipFile(io.BytesIO(wheel({name: "x"})))
        fails(lambda z=z: A.members(z), "unsafe")


def test_intel_dlls_and_source_package():
    files = {"x-1.data/data/Library/bin/sycl.dll": "d", "x-1.data/data/Library/lib/sycl.lib": "l",
             "x-1.data/data/share/doc/a.txt": "t", "x/__init__.py": ""}
    got = [d for _, d in A.members(zipfile.ZipFile(io.BytesIO(wheel(files))))]
    assert got == ["Library/bin/sycl.dll", "x/__init__.py"]
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "abc-rocm-1.tar.gz")
        with tarfile.open(path, "w:gz") as t:
            for name in ("rocm-1/setup.py", "rocm-1/src/rocm_sdk/__init__.py",
                         "rocm-1/src/rocm.egg-info/PKG-INFO"):
                i = tarfile.TarInfo(name)
                i.size = 2
                t.addfile(i, io.BytesIO(b"#\n"))
        A.unpack([path], os.path.join(d, "out"))
        assert os.listdir(os.path.join(d, "out")) == ["rocm_sdk"]
        with tarfile.open(path, "w:gz") as t:
            t.addfile(tarfile.TarInfo("rocm-1/src/../../evil.py"))
        fails(lambda: A.unpack([path], os.path.join(d, "out")), "unsafe")


def test_try_out_reports_failure():
    """The real separate process: an empty folder can't work, and must say so."""
    old = A.check_command
    code = ("import json,sys; json.dump({'ok': False, 'error': 'x\\nImportError: no torch'}, "
            "open(sys.argv[1], 'w'))")
    try:
        with tempfile.TemporaryDirectory() as d:
            A.check_command = lambda folder, result: [sys.executable, "-c", code, result]
            fails(lambda: A.try_out(os.path.join(d, "s")), "no torch")
            A.check_command = lambda f, r: [sys.executable, "-c", "import os; os._exit(3)"]
            fails(lambda: A.try_out(os.path.join(d, "s")), "exit code 3")
            A.check_command = lambda f, r: [sys.executable, "-c", "import time; time.sleep(60)"]
            fails(lambda: A.try_out(os.path.join(d, "s"), timeout=0.5), "too long")
    finally:
        A.check_command = old


def test_real_http():
    """The default opener against a local server that supports ranges."""
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            data, rng = WHEELS[self.path[1:3]], self.headers["Range"]
            start = int(re.match(r"bytes=(\d+)-", rng)[1]) if rng else 0
            self.send_response(206 if rng else 200)
            self.send_header("Content-Length", str(len(data) - start))
            self.end_headers()
            # the first request breaks off halfway
            self.wfile.write(data[start:] if rng or self.path[1:3] == "bb"
                             else data[:len(data) // 2])
            self.close_connection = True

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    old = A._open
    A._open = lambda req: urllib.request.build_opener(
        urllib.request.ProxyHandler({})).open(req, timeout=10)
    try:
        with tempfile.TemporaryDirectory() as root, quick():
            m = manifest(f"http://127.0.0.1:{srv.server_port}")
            assert A.install(root, "win-xpu", manifest=m, tester=fake_test,
                             opener=A._open)
    finally:
        A._open = old
        srv.shutdown()


# -- the dialog --------------------------------------------------------------

class Settings(dict):
    def value(self, k, d=None):
        return self.get(k, d)

    setValue = dict.__setitem__


def test_dialog():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QThreadPool
    from PySide6.QtWidgets import QApplication
    from studio import ai_dialog
    app = QApplication.instance() or QApplication([])

    def settle(until):
        import time
        end = time.monotonic() + 10
        while not until():
            assert time.monotonic() < end, "timed out"
            app.processEvents()
        QThreadPool.globalInstance().waitForDone()
        app.processEvents()

    assert not ai_dialog.offered()                        # a source install: no change
    assert ai_dialog.startup(Settings()) is None
    net = Net(*[urllib.error.URLError("offline")] * 4)
    old, A.needs_restart = A.needs_restart, lambda i: True     # don't import a real torch
    try:
        with tempfile.TemporaryDirectory() as root, quick():
            d = ai_dialog.AiDialog(Settings({"ai/folder": root}), manifest=manifest(),
                                   detect=lambda: hw(gpus=["Arc Test"], intel=True),
                                   install=lambda *a, **k: A.install(*a, opener=net,
                                                                     tester=fake_test, **k))
            settle(lambda: d.cmb.count())
            assert d.cmb.count() == 2 and d.cmb.currentData() == "win-xpu"
            assert "recommended" in d.cmb.itemText(0) and "Arc Test" in d.lbl_gpu.text()
            assert "3 MB download" in d.lbl_size.text() and d.b_get.isEnabled()
            assert net.log == [] and os.listdir(root) == []    # nothing before the user agrees
            d.start()
            assert d.busy and not d.b_get.isEnabled()
            settle(lambda: not d.busy)
            assert "offline" in d.lbl_msg.text() and d.b_get.text() == "Try again"
            assert d.b_get.isEnabled()
            d.start()
            settle(lambda: not d.busy)
            assert "installed" in d.lbl_msg.text() and "Fake GPU" in d.lbl_state.text()
            assert not d.b_get.isEnabled() and d.b_remove.isEnabled()
            d.remove()
            assert "Not installed" in d.lbl_state.text() and d.b_get.isEnabled()
    finally:
        A.needs_restart = old


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
    print("\naiparts tests done")
