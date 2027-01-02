"""Offline tests for the external AI: a stand-in program and a stand-in local server.

    .venv/Scripts/python tests/test_ownai.py
"""
import base64
import email
import http.server
import io
import json
import os
import sys
import tempfile
import threading
import time
import urllib.parse

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402

from studio import cloudai, keystore, ownai  # noqa: E402
from studio.ownai import CLOUD, COMFY, OwnAi, OwnAiError, PROGRAM, SERVER  # noqa: E402

FAKE = """
import sys, time
from PIL import Image
src, dst, mode = sys.argv[1:4]
im = Image.open(src)
if mode == "fail":
    sys.exit("out of memory")
if mode == "hang":
    time.sleep(60)
if mode == "text":
    open(dst, "w").write("hello")
elif mode == "black":
    Image.new("RGB", (im.width * 2, im.height * 2)).save(dst)
elif mode == "small":
    im.resize((im.width // 2, im.height // 2)).save(dst)
elif mode == "square":
    im.resize((im.width * 2, im.width * 2)).save(dst)
elif mode == "double":
    im.resize((im.width * 2, im.height * 2)).save(dst)
elif mode != "nothing":
    im.resize((im.width * 4, im.height * 4)).save(dst)
"""


class Settings(dict):
    def value(self, k, default=None):
        return self.get(k, default)

    def setValue(self, k, v):
        self[k] = str(v)                 # as an .ini file gives it back


def picture():
    img = np.zeros((20, 30, 3), np.float32)
    img[:, :15] = (1.0, 0.5, 0.0)
    return img


def fails(fn, *words):
    try:
        fn()
    except OwnAiError as e:
        assert all(w in str(e) for w in words), e
        return
    raise AssertionError("no error")


def program(folder, mode="ok"):
    script = os.path.join(folder, "my upscaler.py")
    with open(script, "w") as f:
        f.write(FAKE)
    return OwnAi(PROGRAM, sys.executable, f'"{script}" {{input}} {{output}} {mode}')


def test_settings():
    s = Settings()
    assert not OwnAi.load(s).ready()
    c = OwnAi(SERVER, "", "{input} {output}", "http://127.0.0.1:1", "R-ESRGAN 4x+")
    c.save(s)
    assert OwnAi.load(s) == c and c.ready()
    assert c.name() == "R-ESRGAN 4x+ on 127.0.0.1:1"


def test_options():
    assert ownai.split_args(r'-m "C:\My models\x" -i {input} #1') == \
        ["-m", r"C:\My models\x", "-i", "{input}", "#1"]
    fails(lambda: ownai.split_args('-m "x'), "quote")
    fails(lambda: ownai.command(OwnAi(PROGRAM, sys.executable, "-i {input}"), "a", "b"), "{output}")
    fails(lambda: ownai.command(OwnAi(PROGRAM, "no-such-program"), "a", "b"), "wasn't found")
    # file names are put in after splitting, so spaces and quotes in them are harmless
    cmd = ownai.command(OwnAi(PROGRAM, sys.executable, "--in={input} {output}"), 'a "b', "c d")
    assert cmd[1:] == ['--in=a "b', "c d"]


def test_program():
    with tempfile.TemporaryDirectory() as d:
        out = ownai.upscale(picture(), program(d))
        assert out.shape == (80, 120, 3) and out.dtype == np.float32
        assert np.abs(out[40, 20] - (1.0, 0.5, 0.0)).max() < 0.01 and out[40, 100].max() < 0.01


def test_other_factors_are_made_to_fit():
    with tempfile.TemporaryDirectory() as d:
        c = program(d, "double")
        assert ownai.run(picture(), c).size == (60, 40)
        assert ownai.upscale(picture(), c, scale=2).shape == (40, 60, 3)
        assert ownai.upscale(picture(), program(d), scale=2).shape == (40, 60, 3)     # a 4x model
        out = ownai.upscale(picture(), c)
        assert out.shape == (80, 120, 3) and np.abs(out[40, 20] - (1.0, 0.5, 0.0)).max() < 0.01


def test_program_failures():
    with tempfile.TemporaryDirectory() as d:
        for mode, word in (("fail", "out of memory"), ("nothing", "no picture"),
                           ("text", "can't be opened"), ("black", "black"), ("small", "smaller"),
                           ("square", "shape")):
            fails(lambda m=mode: ownai.upscale(picture(), program(d, m)), word)
    fails(lambda: ownai.upscale(picture(), OwnAi()), "set up")


def test_program_is_stopped():
    """Too slow, or ExtraStudio is closed: nothing keeps running."""
    class Closed(BaseException):
        pass

    def closed(_):
        raise Closed

    with tempfile.TemporaryDirectory() as d:
        c, old, t = program(d, "hang"), ownai.TIMEOUT, time.monotonic()
        try:
            ownai.TIMEOUT = 1
            fails(lambda: ownai.upscale(picture(), c), "longer")
        finally:
            ownai.TIMEOUT = old
        try:
            ownai.upscale(picture(), c, closed)
        except Closed:
            pass
        else:
            raise AssertionError("still running")
        assert time.monotonic() - t < 30


def test_addresses():
    assert ownai.address(" 127.0.0.1:7860/ ") == ("http://127.0.0.1:7860", False)
    for ok in ("http://192.168.1.20:7860", "https://10.0.0.5", "http://[::1]:7860"):
        assert ownai.address(ok) == ownai.address(ok, True) == (ok, False)
    for bad in ("http://8.8.8.8", "http://[2001:4860:4860::8888]:80", "https://8.8.8.8"):
        fails(lambda b=bad: ownai.address(b), "internet")
    for bad in ("", "ftp://127.0.0.1", "http://127.0.0.1:port"):
        fails(lambda b=bad: ownai.address(b), "isn't a server address")
    # with the user's consent: yes, but only where nobody can listen in
    assert ownai.address("https://8.8.8.8/x/", True) == ("https://8.8.8.8/x", True)
    assert ownai.address("8.8.8.8:8188", True) == ("https://8.8.8.8:8188", True)
    fails(lambda: ownai.address("http://8.8.8.8", True), "https://")


def test_consent_is_for_one_place():
    c = OwnAi(COMFY, url="https://8.8.8.8", upscaler="4x.pth")
    assert not c.online() and "(online)" not in c.name()
    fails(lambda: ownai.upscale(picture(), c), "on the internet")
    c.online_ok = "fal.ai"                              # agreed to something else
    fails(lambda: ownai.upscale(picture(), c), "on the internet")
    c.online_ok = "8.8.8.8"
    assert c.online() and "(online)" in c.name()
    assert not OwnAi(CLOUD, service="replicate", key="k", online_ok="fal.ai").ready()
    assert not OwnAi(CLOUD, service="gone", key="k").ready()


class Server(http.server.BaseHTTPRequestHandler):
    asked = signed = None

    def log_message(self, *a):
        pass

    def reply(self, obj):
        data = json.dumps(obj).encode()
        self.send_response(200)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        Server.signed = self.headers["Authorization"]
        if self.path.startswith("/locked/"):
            self.send_error(401)
        elif self.path == "/sdapi/v1/upscalers":
            self.reply([{"name": "None"}, {"name": "Lanczos"}, {"name": "R-ESRGAN 4x+"}])
        elif self.path.startswith("/away/"):
            self.send_response(302)
            self.send_header("Location", "/sdapi/v1/upscalers")
            self.end_headers()
        elif self.path.startswith("/page/"):
            self.reply("hello")
        else:
            self.send_error(404)

    def do_POST(self):
        q = Server.asked = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if q["upscaler_1"] == "slow":
            time.sleep(5)
        if q["upscaler_1"] == "broken":
            return self.reply({"image": None})
        im = Image.open(io.BytesIO(base64.b64decode(q["image"])))
        n, b = q["upscaling_resize"], io.BytesIO()
        im.resize((im.width * n, im.height * n)).save(b, "PNG")
        self.reply({"html_info": "", "image": base64.b64encode(b.getvalue()).decode()})


def serve(handler=Server):
    s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s, f"http://127.0.0.1:{s.server_port}"


def test_server():
    s, url = serve()
    try:
        c = OwnAi(SERVER, url=url, upscaler="R-ESRGAN 4x+")
        assert ownai.server_upscalers(c) == ["Lanczos", "R-ESRGAN 4x+"]
        assert Server.signed is None
        for key, sent in (("me:pass", "Basic bWU6cGFzcw=="), ("token", "Bearer token")):
            ownai.server_upscalers(OwnAi(SERVER, url=url, key=key))
            assert Server.signed == sent
        fails(lambda: ownai.server_upscalers(OwnAi(SERVER, url=url + "/locked")), "sign-in")
        out = ownai.upscale(picture(), c)
        assert out.shape == (80, 120, 3) and np.abs(out[30, 10] - (1.0, 0.5, 0.0)).max() < 0.01
        assert ownai.upscale(picture(), c, scale=2).shape == (40, 60, 3)
        assert Server.asked["upscaling_resize"] == 2
        ownai.upscale(picture(), c)
        assert Server.asked["upscaler_1"] == "R-ESRGAN 4x+" and Server.asked["upscaling_resize"] == 4
        fails(lambda: ownai.upscale(picture(), OwnAi(SERVER, url=url, upscaler="broken")),
              "no picture")
        # ExtraStudio is closed meanwhile: it doesn't wait for the server
        calls, t = [], time.monotonic()

        def closed(text):
            calls.append(text)
            if len(calls) > 1:
                raise KeyboardInterrupt
        try:
            ownai.upscale(picture(), OwnAi(SERVER, url=url, upscaler="slow"), closed)
        except KeyboardInterrupt:
            assert time.monotonic() - t < 4
        else:
            raise AssertionError("waited for the server")
        fails(lambda: ownai.server_upscalers(OwnAi(SERVER, url=url + "/away")), "302")
        fails(lambda: ownai.server_upscalers(OwnAi(SERVER, url=url + "/page")), "list")
        fails(lambda: ownai.server_upscalers(OwnAi(SERVER, url=url + "/none")), "--api")
    finally:
        s.shutdown()
        s.server_close()
    fails(lambda: ownai.server_upscalers(OwnAi(SERVER, url=url)), "can't be reached")


class Comfy(http.server.BaseHTTPRequestHandler):
    """As ComfyUI's server.py answers (read 2027-01-02)."""
    files, jobs = {}, {}

    def log_message(self, *a):
        pass

    def reply(self, data, code=200):
        self.send_response(code)
        self.end_headers()
        self.wfile.write(data if isinstance(data, bytes) else json.dumps(data).encode())

    def do_GET(self):
        path, _, query = self.path.partition("?")
        if path == "/models/upscale_models":
            return self.reply(["4x.pth", "broken.pth"])
        if path.startswith("/history/"):
            job = self.jobs.get(path.rpartition("/")[2])
            if job and job[0] > 0:
                job[0] -= 1                             # still busy
                return self.reply({})
            return self.reply({path.rpartition("/")[2]: job[1]})
        if path == "/view":
            q = dict(urllib.parse.parse_qsl(query, keep_blank_values=True))
            assert q["type"] == "temp" and q["subfolder"] == ""
            return self.reply(self.files[q["filename"]])
        self.send_error(404)

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        if self.path == "/upload/image":
            m = email.message_from_bytes(b"Content-Type: " + self.headers["Content-Type"].encode()
                                         + b"\r\n\r\n" + body)
            parts = {p.get_param("name", header="content-disposition"): p for p in m.get_payload()}
            assert parts["type"].get_payload() == "temp"    # not left in ComfyUI's input folder
            name = parts["image"].get_filename()
            self.files[name] = parts["image"].get_payload(decode=True)
            return self.reply({"name": name, "subfolder": "", "type": "temp"})
        p = json.loads(body)["prompt"]
        model = p["2"]["inputs"]["model_name"]
        if model not in ("4x.pth", "broken.pth"):
            return self.reply({"error": {"message": "Prompt outputs failed validation"}, "node_errors": {
                "2": {"errors": [{"message": "Value not in list", "details": f"model_name: '{model}'"}]}}}, 400)
        if model == "broken.pth":
            self.jobs["b"] = [0, {"outputs": {}, "status": {"status_str": "error", "messages": [
                ["execution_start", {}], ["execution_error", {"exception_message": "out of memory"}]]}}]
            return self.reply({"prompt_id": "b"})
        name = p["1"]["inputs"]["image"]
        assert name.endswith(" [temp]") and p["4"]["class_type"] == "PreviewImage"
        im, b = Image.open(io.BytesIO(self.files[name[:-7]])), io.BytesIO()
        im.resize((im.width * 4, im.height * 4)).save(b, "PNG")
        self.files["out.png"] = b.getvalue()
        self.jobs["a"] = [1, {"status": {"status_str": "success"}, "outputs": {
            "4": {"images": [{"filename": "out.png", "subfolder": "", "type": "temp"}]}}}]
        self.reply({"prompt_id": "a"})


def test_comfyui():
    s, url = serve(Comfy)
    try:
        c = OwnAi(COMFY, url=url, upscaler="4x.pth")
        assert c.ready() and ownai.server_upscalers(c) == ["4x.pth", "broken.pth"]
        out = ownai.upscale(picture(), c)
        assert out.shape == (80, 120, 3) and np.abs(out[30, 10] - (1.0, 0.5, 0.0)).max() < 0.01
        fails(lambda: ownai.upscale(picture(), OwnAi(COMFY, url=url, upscaler="gone.pth")), "gone.pth")
        fails(lambda: ownai.upscale(picture(), OwnAi(COMFY, url=url, upscaler="broken.pth")), "out of memory")
        fails(lambda: ownai.server_upscalers(OwnAi(COMFY, url=url + "/x")), "ComfyUI")
    finally:
        s.shutdown()
        s.server_close()


class Fal(http.server.BaseHTTPRequestHandler):
    """As fal.ai's queue answers, by its docs (read 2027-01-02)."""
    url, asked, headers_seen, polls, picture, outcome = "", None, [], 0, b"", "ok"

    def log_message(self, *a):
        pass

    def reply(self, data, code=200):
        self.send_response(code)
        self.end_headers()
        self.wfile.write(data if isinstance(data, bytes) else json.dumps(data).encode())

    def do_GET(self):
        Fal.headers_seen.append((self.path, self.headers["Authorization"]))
        if self.path == "/result.png":
            return self.reply(Fal.picture)
        if self.path.endswith("/status"):
            Fal.polls += 1
            if Fal.polls == 1:
                return self.reply({"status": "IN_QUEUE", "request_id": "r1"})
            return self.reply({"status": "COMPLETED", "request_id": "r1",
                               **({"error": "out of memory"} if Fal.outcome == "fail" else {})})
        assert self.path == "/fal-ai/esrgan/requests/r1"
        self.reply({"image": {"url": "http://8.8.8.8/x.png" if Fal.outcome == "unsafe"
                              else Fal.url + "/result.png"}})

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        if self.headers["Authorization"] != "Key id:secret":
            return self.reply({"detail": "invalid key credentials"}, 401)
        assert self.path == "/fal-ai/esrgan" and self.headers["X-Fal-Store-IO"] == "0"
        assert json.loads(self.headers["X-Fal-Object-Lifecycle-Preference"]) == {
            "expiration_duration_seconds": 3600}
        q = Fal.asked = json.loads(body)
        Fal.polls = 0
        im = Image.open(io.BytesIO(base64.b64decode(q["image_url"].partition(",")[2])))
        b = io.BytesIO()
        im.resize((im.width * q["scale"], im.height * q["scale"])).save(b, "PNG")
        Fal.picture = b.getvalue()
        # an address elsewhere must not be given the key
        self.reply({"request_id": "r1", "status": "IN_QUEUE", "status_url": "http://8.8.8.8/steal"})


def test_cloud():
    s, url = serve(Fal)
    fal = cloudai.SERVICES["fal"]
    fal.api = Fal.url = url
    try:
        c = OwnAi(CLOUD, key="id:secret", online_ok="fal.ai")
        said = []
        out = ownai.upscale(picture(), c, said.append)
        assert out.shape == (80, 120, 3) and np.abs(out[30, 10] - (1.0, 0.5, 0.0)).max() < 0.01
        assert ownai.upscale(picture(), c, scale=2).shape == (40, 60, 3) and Fal.asked["scale"] == 2
        ownai.upscale(picture(), c)
        assert Fal.asked["scale"] == 4 and Fal.asked["model"] == "RealESRGAN_x4plus"
        assert "online" in said[0] and "fal.ai" in said[0]
        assert dict(Fal.headers_seen)["/result.png"] is None        # the key isn't for the download
        for outcome, word in (("fail", "out of memory"), ("unsafe", "unsafe")):
            Fal.outcome = outcome
            fails(lambda: ownai.upscale(picture(), c), word)
        fails(lambda: ownai.upscale(picture(), OwnAi(CLOUD, key="wrong", online_ok="fal.ai")), "didn't accept")
        fails(lambda: ownai.upscale(picture(), OwnAi(CLOUD, key="a\nb", online_ok="fal.ai")), "characters")
        # nothing is sent before the user agreed
        Fal.asked = None
        fails(lambda: ownai.upscale(picture(), OwnAi(CLOUD, key="id:secret")), "set up")
        assert Fal.asked is None
    finally:
        del fal.api
        Fal.outcome = "ok"
        s.shutdown()
        s.server_close()


class Rep(http.server.BaseHTTPRequestHandler):
    """As Replicate answers, by its API description (read 2027-01-02)."""
    url, files, asked, deleted, polls, outcome = "", {}, None, [], 0, "ok"
    reply, log_message = Fal.reply, Fal.log_message

    def do_GET(self):
        if self.path == "/result.png":
            assert self.headers["Authorization"] is None
            return self.reply(Rep.files["out"])
        assert self.headers["Authorization"] == "Bearer r8_x"
        if self.path == "/v1/models/nightmareai/real-esrgan":
            return self.reply({"latest_version": {"id": "v" * 64}})
        assert self.path == "/v1/predictions/p1"
        Rep.polls += 1
        if Rep.polls == 1:
            return self.reply({"id": "p1", "status": "starting", "output": None})
        if Rep.outcome == "fail":
            return self.reply({"id": "p1", "status": "failed", "error": "out of memory", "output": None})
        self.reply({"id": "p1", "status": "succeeded", "output": Rep.url + "/result.png"})

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        if self.path == "/v1/files":
            m = email.message_from_bytes(b"Content-Type: " + self.headers["Content-Type"].encode()
                                         + b"\r\n\r\n" + body)
            Rep.files["f1"] = m.get_payload()[0].get_payload(decode=True)
            return self.reply({"id": "f1", "urls": {"get": Rep.url + "/v1/files/f1"}}, 201)
        q = Rep.asked = json.loads(body)
        Rep.polls = 0
        im, b = Image.open(io.BytesIO(Rep.files["f1"])), io.BytesIO()
        im.resize((im.width * q["input"]["scale"], im.height * q["input"]["scale"])).save(b, "PNG")
        Rep.files["out"] = b.getvalue()
        self.reply({"id": "p1", "status": "starting"}, 201)

    def do_DELETE(self):
        Rep.deleted.append(self.path)
        self.send_response(204)
        self.end_headers()


def test_replicate():
    s, url = serve(Rep)
    rep = cloudai.SERVICES["replicate"]
    rep.api = Rep.url = url
    try:
        c = OwnAi(CLOUD, service="replicate", key="r8_x", online_ok="replicate.com")
        out = ownai.upscale(picture(), c)
        assert out.shape == (80, 120, 3) and np.abs(out[30, 10] - (1.0, 0.5, 0.0)).max() < 0.01
        assert Rep.asked["version"] == "v" * 64 and Rep.asked["input"]["image"] == url + "/v1/files/f1"
        assert ownai.upscale(picture(), c, scale=2).shape == (40, 60, 3)
        assert Rep.asked["input"]["scale"] == 2
        Rep.outcome = "fail"
        fails(lambda: ownai.upscale(picture(), c), "out of memory")
        assert Rep.deleted == ["/v1/files/f1"] * 3      # the photo is taken away, also on failure
    finally:
        del rep.api
        s.shutdown()
        s.server_close()


def test_key_is_kept_safe():
    s, c = Settings(), OwnAi(CLOUD, key="id:secret", online_ok="fal.ai")
    assert "secret" not in repr(c)
    c.save(s)
    assert not any("secret" in v or "aWQ6c2VjcmV0" in v for v in s.values())
    assert OwnAi.load(s) == c and OwnAi.load(s).ready()
    if keystore.LASTS:
        s[keystore.SETTING + "fal"] = "AAAA"                    # damaged, or another account's
        assert OwnAi.load(s).key == "" and not OwnAi.load(s).ready()
    OwnAi(CLOUD).save(s)
    assert OwnAi.load(s).key == "" and not s.get(keystore.SETTING + "fal")
    # each place has its own
    OwnAi(CLOUD, service="replicate", key="r8").save(s)
    OwnAi(SERVER, key="me:pass").save(s)
    assert keystore.load(s, "replicate") == "r8" and keystore.load(s, "fal") == ""
    assert OwnAi.load(s).key == "me:pass"


def test_cloud_warnings():
    from PySide6.QtWidgets import QApplication
    from studio import editor, ownai_dialog
    app = QApplication.instance() or QApplication([])
    st, said = Settings(), []
    d = ownai_dialog.OwnAiDialog(st)
    old, ownai_dialog.QMessageBox.warning = ownai_dialog.QMessageBox.warning, lambda *a: said.append(a[2])
    try:
        d.kind.setCurrentIndex(d.kind.findData(CLOUD))
        assert d.pages.currentIndex() == 3 and not d.agree.isChecked()
        for k in range(d.service.count()):              # the warning is never cut off
            d.service.setCurrentIndex(k)
            d.resize(d.minimumSizeHint())
            d.grab()
            w = d.cloud_warning
            assert w.height() >= w.heightForWidth(w.width()), (w.height(), w.width())
        d.service.setCurrentIndex(0)
        d.accept()
        d.key.setText("id:secret")
        d.accept()
        assert "key" in said[0] and "sent online" in said[1] and len(said) == 2
        assert not OwnAi.load(st).ready()
        d.agree.setChecked(True)
        d.service.setCurrentIndex(d.service.findData("replicate"))
        assert not d.agree.isChecked() and not d.key.text()         # asked for each service
        assert "Replicate" in d.cloud_warning.text() and "Replicate" in d.agree.text()
        d.service.setCurrentIndex(d.service.findData("fal"))
        assert d.key.text() == "id:secret"
        d.agree.setChecked(True)
        d.accept()
        assert len(said) == 2 and OwnAi.load(st).ready()
        d.key.clear()                                   # taking the key away again
        d.kind.setCurrentIndex(d.kind.findData(ownai.OFF))
        d.accept()
        assert len(said) == 2 and keystore.load(st, "fal") == ""
        d.kind.setCurrentIndex(d.kind.findData(CLOUD))
        d.key.setText("id:secret")
        d.accept()
        assert OwnAi.load(st).ready()
    finally:
        ownai_dialog.QMessageBox.warning = old
    ed = editor.Editor(st)
    big = next(i for i, x in enumerate(editor.UPSCALE_CHOICES) if x[2])
    ed.cmb_size.setCurrentIndex(big)
    assert ed.lbl_online.isHidden()                     # local: nothing leaves
    ed.cmb_enlarger.setCurrentIndex(ed.cmb_enlarger.findData(editor.EXTERNAL))
    assert not ed.lbl_online.isHidden() and "fal.ai" in ed.lbl_online.text()
    assert "fal.ai (online)" in ed.cmb_enlarger.currentText()
    ed.cmb_size.setCurrentIndex(0)
    assert ed.lbl_online.isHidden()
    OwnAi(COMFY, url="http://127.0.0.1:1", upscaler="x").save(st)
    ed.cmb_size.setCurrentIndex(big)
    assert ed.lbl_online.isHidden()                     # at home
    # the user's own server, but on the internet
    d = ownai_dialog.OwnAiDialog(st)
    d.url.setText("8.8.8.8")
    d.internet.setChecked(True)
    d.accept()
    c = OwnAi.load(st)
    assert c.url == "https://8.8.8.8" and c.online()
    again = ownai_dialog.OwnAiDialog(st)
    assert again.internet.isChecked()
    ed.show_enlarger()
    assert not ed.lbl_online.isHidden() and "8.8.8.8" in ed.lbl_online.text()
    # ticked for a server that is at home: no false alarm
    d.url.setText("http://127.0.0.1:1")
    d.accept()
    assert not OwnAi.load(st).online()
    del app


def test_dialog_server_kinds():
    from PySide6.QtWidgets import QApplication
    from studio import ownai_dialog
    app = QApplication.instance() or QApplication([])
    d = ownai_dialog.OwnAiDialog(Settings())
    d.kind.setCurrentIndex(d.kind.findData(SERVER))
    assert d.url.text() == ownai.DEFAULT_URL and "--api" in d.serv_note.text()
    d.upscaler.setEditText("R-ESRGAN 4x+")
    d.kind.setCurrentIndex(d.kind.findData(COMFY))
    assert d.url.text() == ownai.COMFY_URL and not d.upscaler.currentText()
    d.url.setText("http://192.168.1.20:8188")
    d.kind.setCurrentIndex(d.kind.findData(SERVER))
    assert d.url.text() == "http://192.168.1.20:8188"       # typed by the user: kept
    del app


def wait(app, ready):
    t = time.monotonic()
    while not ready():
        assert time.monotonic() - t < 60, "timed out"
        app.processEvents()
        time.sleep(0.01)


def test_dialog_and_export():
    from PySide6.QtWidgets import QApplication
    from studio import editor, engine, ownai_dialog
    app = QApplication.instance() or QApplication([])
    s, url = serve()
    with tempfile.TemporaryDirectory() as folder:
        try:
            st = Settings()
            d = ownai_dialog.OwnAiDialog(st)
            assert not d.b_test.isEnabled()
            d.kind.setCurrentIndex(d.kind.findData(SERVER))
            d.url.setText(url)
            d.find()
            wait(app, d.b_find.isEnabled)
            d.upscaler.setCurrentIndex(d.upscaler.findText("R-ESRGAN 4x+"))
            d.test()
            wait(app, d.b_test.isEnabled)
            assert "It works" in d.msg.text() and "512×384" in d.msg.text(), d.msg.text()
        finally:
            s.shutdown()
            s.server_close()
        d.test()
        wait(app, d.b_test.isEnabled)
        assert d.msg.text().startswith("The AI server"), d.msg.text()
        c = program(folder)
        d.kind.setCurrentIndex(d.kind.findData(PROGRAM))
        d.program.setText(c.program)
        d.args.setText(c.args)
        assert not st                                   # nothing stored before Save

        # the export: asks for the setup first, then runs the 3x picture through the AI
        ed = editor.Editor(st)
        i = next(i for i, x in enumerate(editor.UPSCALE_CHOICES) if x[2])
        assert ed.cmb_enlarger.isHidden()               # a choice for big prints only
        ed.cmb_size.setCurrentIndex(i)
        assert not ed.cmb_enlarger.isHidden() and ed.cmb_enlarger.currentData() == editor.LOCAL
        ed.cmb_enlarger.setCurrentIndex(ed.cmb_enlarger.findData(editor.EXTERNAL))
        assert "not set up" in ed.cmb_enlarger.currentText()
        ed.lf = editor.FlatSource([(picture() * 255).astype(np.uint8)])
        wanted, path = [], os.path.join(folder, "out.png")
        ed.ownAiWanted.connect(lambda: wanted.append(1))
        ed._ask = lambda *a: path
        ed.export_picture()
        assert wanted == [1] and not os.path.exists(path)
        d.accept()
        assert OwnAi.load(st).ready()
        ed.show_enlarger()
        assert ed.cmb_enlarger.currentText() == "External: " + os.path.basename(c.program)
        assert editor.Editor(st).cmb_enlarger.currentData() == editor.EXTERNAL      # remembered
        said = []
        ed.status.connect(said.append)
        ed.export_picture()
        wait(app, lambda: any(x.startswith("Exported") for x in said))
        with Image.open(path) as im:
            assert im.size == (30 * engine.HQ * 4, 20 * engine.HQ * 4)

        # the same at 2x
        os.remove(path)
        said.clear()
        ed.cmb_size.setCurrentIndex(next(i for i, x in enumerate(editor.UPSCALE_CHOICES)
                                         if x[0] == editor.MEDIUM))
        ed.export_picture()
        wait(app, lambda: any(x.startswith("Exported →") for x in said))
        with Image.open(path) as im:
            assert im.size == (30 * engine.HQ * 2, 20 * engine.HQ * 2)

        # local stays local, however well the external AI is set up
        ed.cmb_enlarger.setCurrentIndex(ed.cmb_enlarger.findData(editor.LOCAL))
        used, old = [], (editor.upscale.available, editor.upscale.ai_upscale, ownai.upscale)
        try:
            editor.upscale.available = lambda: True
            editor.upscale.ai_upscale = lambda img, *a, **k: used.append("local") or np.repeat(np.repeat(img, 4, 0), 4, 1)
            ownai.upscale = lambda img, *a: used.append("external") or img
            said.clear()
            ed.export_picture()
            wait(app, lambda: any(x.startswith("Exported") for x in said))
        finally:
            editor.upscale.available, editor.upscale.ai_upscale, ownai.upscale = old
        assert used == ["local"]
        with Image.open(path) as im:                    # made larger, then resized
            assert im.size == (30 * engine.HQ * 2, 20 * engine.HQ * 2)


def test_status_line():
    """The external AI shows as set up, also when ExtraStudio's own AI isn't installed."""
    from types import SimpleNamespace
    from PySide6.QtWidgets import QApplication, QLabel
    from studio.app import MainWindow
    app = QApplication.instance() or QApplication([])
    st = Settings()
    w = SimpleNamespace(settings=st, ai_device_label=QLabel())
    MainWindow._set_device(w, "auto", announce=False)
    assert w.ai_device_label.text().startswith("Built-in AI: ")
    assert "External AI" not in w.ai_device_label.text()
    OwnAi(PROGRAM, "upscaler").save(st)
    MainWindow._set_device(w, "auto", announce=False)
    assert w.ai_device_label.text().endswith("External AI: set up")
    del app


if __name__ == "__main__":
    n = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            keystore._now.clear()        # keys that one test left in memory (Linux, macOS)
            fn()
            print("ok", name)
            n += 1
    print(f"{n} tests passed")
