"""Offline tests for the external AI: a stand-in program and a stand-in local server.

    .venv/Scripts/python tests/test_ownai.py
"""
import base64
import http.server
import io
import json
import os
import sys
import tempfile
import threading
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402

from studio import ownai  # noqa: E402
from studio.ownai import OwnAi, OwnAiError, PROGRAM, SERVER  # noqa: E402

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


def test_only_local_addresses():
    assert ownai.local_url(" 127.0.0.1:7860/ ") == "http://127.0.0.1:7860"
    for ok in ("http://192.168.1.20:7860", "https://10.0.0.5", "http://[::1]:7860"):
        assert ownai.local_url(ok) == ok
    for bad in ("http://8.8.8.8", "http://[2001:4860:4860::8888]:80"):
        fails(lambda b=bad: ownai.local_url(b), "internet")
    for bad in ("", "ftp://127.0.0.1", "http://127.0.0.1:port"):
        fails(lambda b=bad: ownai.local_url(b), "isn't a server address")


class Server(http.server.BaseHTTPRequestHandler):
    asked = None

    def log_message(self, *a):
        pass

    def reply(self, obj):
        data = json.dumps(obj).encode()
        self.send_response(200)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/sdapi/v1/upscalers":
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


def serve():
    s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Server)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s, f"http://127.0.0.1:{s.server_port}"


def test_server():
    s, url = serve()
    try:
        c = OwnAi(SERVER, url=url, upscaler="R-ESRGAN 4x+")
        assert ownai.server_upscalers(c) == ["Lanczos", "R-ESRGAN 4x+"]
        out = ownai.upscale(picture(), c)
        assert out.shape == (80, 120, 3) and np.abs(out[30, 10] - (1.0, 0.5, 0.0)).max() < 0.01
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

        # local stays local, however well the external AI is set up
        ed.cmb_enlarger.setCurrentIndex(ed.cmb_enlarger.findData(editor.LOCAL))
        used, old = [], (editor.upscale.available, editor.upscale.ai_upscale, ownai.upscale)
        try:
            editor.upscale.available = lambda: True
            editor.upscale.ai_upscale = lambda img, *a, **k: used.append("local") or img
            ownai.upscale = lambda img, *a: used.append("external") or img
            said.clear()
            ed.export_picture()
            wait(app, lambda: any(x.startswith("Exported") for x in said))
        finally:
            editor.upscale.available, editor.upscale.ai_upscale, ownai.upscale = old
        assert used == ["local"]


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
            fn()
            print("ok", name)
            n += 1
    print(f"{n} tests passed")
