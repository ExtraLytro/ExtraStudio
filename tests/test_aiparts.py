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
import tempfile
import threading
import urllib.error
import urllib.request
import zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from extralytro import aiparts as A  # noqa: E402

PY = "%d.%d" % sys.version_info[:2]


def hw(system="win32", machine="amd64", nvidia=False, cap=None, gpus=()):
    return {"system": system, "machine": machine, "nvidia": nvidia, "cuda_cap": cap,
            "gpus": list(gpus)}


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
    return {"python": python, "targets": {"win-directml": pk, "win-cpu": pk[:1]}}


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


def install(root, net, target="win-directml", **k):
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
    assert C(hw(gpus=["AMD Radeon RX 9070 XT"])) == "win-directml"
    assert C(hw(gpus=["Intel Arc"])) == "win-directml"
    assert C(hw(nvidia=True, cap=8.6, gpus=["NVIDIA"])) == "win-cuda"
    assert C(hw(nvidia=True, cap=None, gpus=["NVIDIA"])) == "win-cuda"
    assert C(hw(nvidia=True, cap=12.0, gpus=["NVIDIA"])) == "win-directml"   # RTX 50
    assert C(hw()) == "win-cpu"
    assert C(hw("linux", "x86_64", nvidia=True, cap=8.6)) == "linux-cuda"
    assert C(hw("linux", "x86_64", nvidia=True, cap=12.0)) == "linux-cuda128"
    assert C(hw("linux", "x86_64", nvidia=True, cap=13.0)) == "linux-cpu"    # not out yet
    assert C(hw("linux", "x86_64")) == "linux-cpu"
    assert C(hw("darwin", "arm64")) == "mac-mps"
    for h in (hw("darwin", "x86_64"), hw("linux", "aarch64"), hw("win32", "arm64")):
        assert C(h) is None and A.available_targets(h) == []
    assert A.available_targets(hw(nvidia=True, cap=8.6)) == ["win-cuda", "win-directml",
                                                             "win-cpu"]
    assert A.available_targets(hw(nvidia=True, cap=12.0)) == ["win-directml", "win-cuda128",
                                                              "win-cpu"]


def test_setup_choice():
    """setup.bat / setup.sh pick the back-end the packaged app would."""
    sys.path.insert(0, os.path.join(os.path.dirname(A.MANIFEST), "..", "tools"))
    import install_deps as D
    rtx50 = dict(nvidia=True, cap=12.0, gpus=["NVIDIA GeForce RTX 5080"])
    rtx40 = dict(nvidia=True, cap=8.9, gpus=["NVIDIA GeForce RTX 4080"])
    assert D.choose_backend(hw(**rtx50)) == "directml"
    assert D.choose_backend(hw(**rtx50), cuda=True) == "cuda128"
    assert D.choose_backend(hw(**rtx50), cpu=True) == "cpu"
    assert D.choose_backend(hw("linux", "x86_64", **rtx50)) == "cuda128"
    for h in (hw(**rtx40), hw("linux", "x86_64", **rtx40), hw(nvidia=True)):
        assert D.choose_backend(h) == "cuda"            # cap unknown (old driver): CUDA as before
        assert D.choose_backend(h, cpu=True) == "cpu"
        assert D.choose_backend(h, cuda=True) == "cuda"
    amd = hw(gpus=["AMD Radeon RX 9070 XT"])
    assert D.choose_backend(amd) == D.choose_backend(amd, cuda=True) == "directml"
    assert D.choose_backend(hw()) == D.choose_backend(hw("linux", "aarch64")) == "cpu"
    assert D.choose_backend(hw("darwin", "arm64")) == "mps"
    # an earlier setup's CUDA build has to go, and the other way round
    assert D.wrong_build("2.4.1+cu124", "directml") and D.wrong_build("2.4.1+cpu", "cuda")
    assert not D.wrong_build("2.4.1+cu124", "cuda") and not D.wrong_build("2.4.1+cpu", "cpu")
    assert D.wrong_build("2.4.1+cu124", "cuda128") and D.wrong_build("2.11.0+cu128", "cuda")
    assert D.wrong_build("2.11.0+cu128", "directml") and D.wrong_build("2.4.1", "cuda128")
    assert not D.wrong_build("2.11.0+cu128", "cuda128") and not D.wrong_build("2.4.1", "mps")
    assert not D.wrong_build(None, "cuda")


def test_detection():
    old = A._run, A.shutil.which, A.sys.platform

    class R:
        def __init__(self, out, code=0):
            self.stdout, self.returncode = out, code
    try:
        A.sys.platform = "win32"
        A.shutil.which = lambda n: None
        A._run = lambda cmd, t: R("AMD Radeon RX 9070 XT\n\nIntel(R) UHD\n")
        d = A.detect()
        assert d["gpus"] == ["AMD Radeon RX 9070 XT", "Intel(R) UHD"] and not d["nvidia"]
        A.shutil.which = lambda n: "nvidia-smi"
        A._run = lambda cmd, t: R("6.1\n8.9\n" if "--query-gpu=compute_cap" in cmd else "GPU\n")
        d = A.detect()
        assert d["nvidia"] and d["cuda_cap"] == 8.9
        A._run = lambda cmd, t: R("", 9)                 # driver tool there, no card
        assert not A.detect()["nvidia"]

        def boom(cmd, t):
            raise OSError("no")
        A._run = boom
        d = A.detect()
        assert not d["nvidia"] and d["gpus"] == []
    finally:
        A._run, A.shutil.which, A.sys.platform = old


def test_real_manifest():
    m = A.load_manifest()
    assert m["python"] == "3.12"
    assert set(m["targets"]) == {"win-cuda", "win-cuda128", "win-directml", "win-cpu",
                                 "linux-cuda", "linux-cuda128", "linux-cpu", "mac-mps"}
    for t, pkgs in m["targets"].items():
        names = [p["name"] for p in pkgs]
        assert len(set(names)) == len(names)
        # the app brings its own numpy and Pillow; a second copy would clash
        assert not {"numpy", "pillow", "pyside6"} & set(names), t
        assert {"torch", "transformers", "einops"} <= set(names)
        assert ("torch-directml" in names) == (t == "win-directml")
        torch = next(p for p in pkgs if p["name"] == "torch")
        pin = A.TORCH_128 if t.endswith("cuda128") else A.TORCH
        assert torch["version"].split("+")[0] == pin.split("==")[1]
        assert ("cu128" in torch["version"]) == t.endswith("cuda128")
        assert ("cu124" in torch["version"]) == t.endswith("cuda")
        for p in pkgs:
            assert re.fullmatch(r"[0-9a-f]{64}", p["sha256"]) and p["size"] > 0 < p["unpacked"]
            assert re.match(r"https://(files\.pythonhosted|download\.pytorch)\.org/", p["url"])
            assert p["file"].endswith(".whl") and "/" not in p["file"]
            if "none-any" not in p["file"]:
                assert {"win": "win_amd64", "lin": "x86_64", "mac": "macosx"}[t[:3]] in p["file"]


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
            assert A.activate(root)["target"] == "win-directml"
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
        pk = manifest()["targets"]["win-directml"]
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
            assert A.install(root, "win-directml", manifest=m, tester=fake_test,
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
                                   detect=lambda: hw(gpus=["Radeon Test"]),
                                   install=lambda *a, **k: A.install(*a, opener=net,
                                                                     tester=fake_test, **k))
            settle(lambda: d.cmb.count())
            assert d.cmb.count() == 2 and d.cmb.currentData() == "win-directml"
            assert "recommended" in d.cmb.itemText(0) and "Radeon Test" in d.lbl_gpu.text()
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
