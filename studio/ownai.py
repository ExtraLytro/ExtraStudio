# Copyright (C) 2027 Makis
# SPDX-License-Identifier: GPL-3.0-or-later
"""External AI: big prints enlarged by an upscaler the user already has, instead of the
built-in one (upscale.py).

Two kinds, both on the user's own computer or home network:
    program   any command-line upscaler that reads one picture file and writes another,
              such as Real-ESRGAN (realesrgan-ncnn-vulkan)
    server    an AI server with the AUTOMATIC1111 web API, such as Stable Diffusion
              web UI or Forge started with --api

ExtraStudio opens no model files for this, so the model checksums (modelfiles.py) don't
apply: the user's own program runs the user's own model. Needs no torch. Pictures are never
sent to an address on the internet.
"""
from __future__ import annotations

import base64
import binascii
import io
import ipaddress
import json
import logging
import os
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

import numpy as np
from PIL import Image

log = logging.getLogger("extralytro.studio")

OFF, PROGRAM, SERVER = "", "program", "server"
DEFAULT_ARGS = "-i {input} -o {output} -n realesrgan-x4plus"
DEFAULT_URL = "http://127.0.0.1:7860"
TIMEOUT = 30 * 60                        # seconds; a slow processor can need many minutes
MAX_REPLY = 512 << 20                    # bytes
SCALE = 4                                # a big print is this many times the 3x picture


class OwnAiError(RuntimeError):
    """The user's own AI gave no usable picture."""


@dataclass
class OwnAi:
    kind: str = OFF
    program: str = ""
    args: str = DEFAULT_ARGS
    url: str = DEFAULT_URL
    upscaler: str = ""

    @classmethod
    def load(cls, settings):
        c = cls()
        for k, default in vars(cls()).items():
            v = settings.value("own_ai/" + k)
            if v is not None:
                try:
                    setattr(c, k, type(default)(v))
                except ValueError:
                    pass                 # a damaged setting: keep the default
        return c

    def save(self, settings):
        for k, v in vars(self).items():
            settings.setValue("own_ai/" + k, v)

    def ready(self) -> bool:
        return bool(self.kind == PROGRAM and self.program
                    or self.kind == SERVER and self.url and self.upscaler)

    def name(self) -> str:
        """Where the work is done, for the user."""
        if self.kind == SERVER:
            return f"{self.upscaler} on {self.url.partition('://')[2] or self.url}"
        return os.path.basename(self.program)


def upscale(img01, cfg, progress=None):
    """A float RGB picture in [0,1], SCALE times larger. An AI that enlarges by another
    factor is resized to fit, so a big print always has the size its name promises."""
    out = run(img01, cfg, progress)
    size = img01.shape[1] * SCALE, img01.shape[0] * SCALE
    if (out.width, out.height) != size:
        log.info("external AI: resized from %dx%d to %dx%d", out.width, out.height, *size)
        out = out.resize(size, Image.LANCZOS)
    return np.asarray(out).astype(np.float32) / 255


def run(img01, cfg, progress=None):
    """What the user's AI makes of the picture, in whatever larger size it returns."""
    if not cfg.ready():
        raise OwnAiError("The external AI isn't set up yet (Settings → External AI…).")
    src = Image.fromarray((np.clip(img01, 0, 1) * 255 + 0.5).astype(np.uint8))
    out = (_program if cfg.kind == PROGRAM else _server)(src, cfg, progress or (lambda _: None))
    _check(src, out)
    return out


def _check(src, out):
    if out.width < src.width or out.height < src.height:
        raise OwnAiError(f"Your AI returned a smaller picture ({out.width}×{out.height}) than it "
                         f"was given ({src.width}×{src.height}).")
    if abs(out.width / out.height / (src.width / src.height) - 1) > 0.02:
        raise OwnAiError(f"Your AI changed the picture's shape ({src.width}×{src.height} became "
                         f"{out.width}×{out.height}).")
    # a known fault of Real-ESRGAN on some graphics cards
    if np.asarray(out).max() < 3 <= np.asarray(src).mean():
        raise OwnAiError("Your AI returned a black picture. A newer graphics driver or another "
                         "model may help.")


def _open(source):
    try:
        with Image.open(source) as im:
            return im.convert("RGB")
    except (OSError, ValueError, Image.DecompressionBombError) as e:
        raise OwnAiError(f"Your AI's result can't be opened as a picture: {e}") from e


# ---- a program on this computer -------------------------------------------

def split_args(text):
    """Split options at spaces. Quotes group words; backslashes stay, for Windows paths."""
    lex = shlex.shlex(text, posix=True, punctuation_chars=False)
    lex.whitespace_split, lex.escape, lex.commenters = True, "", ""
    try:
        return list(lex)
    except ValueError as e:
        raise OwnAiError("The program's options have a quote that isn't closed.") from e


def command(cfg, src, dst):
    args = split_args(cfg.args)
    if not any("{input}" in a for a in args) or not any("{output}" in a for a in args):
        raise OwnAiError("The program's options must contain {input} and {output}.")
    exe = shutil.which(os.path.expanduser(cfg.program))
    if not exe:
        raise OwnAiError(f"The program {cfg.program} wasn't found, or can't be run.")
    return [os.path.abspath(exe)] + [
        a.replace("{input}", src).replace("{output}", dst) for a in args]


def _clean_env():
    """The packaged app points the system at its own libraries; other programs need theirs."""
    env = dict(os.environ)
    if getattr(sys, "frozen", False):
        for k in ("LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH"):
            old = env.pop(k + "_ORIG", None)
            env.pop(k, None)
            if old:
                env[k] = old
    return env


def _program(src, cfg, progress):
    with tempfile.TemporaryDirectory(prefix="extrastudio-", ignore_cleanup_errors=True) as d:
        a, b, said = (os.path.join(d, n) for n in ("input.png", "output.png", "log.txt"))
        cmd = command(cfg, a, b)
        src.save(a)
        log.info("external AI: running %s", os.path.basename(cmd[0]))
        with open(said, "wb") as f:
            try:
                # its own folder, because many look for their models beside them
                p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=f, stderr=f,
                                     cwd=os.path.dirname(cmd[0]), env=_clean_env(),
                                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except OSError as e:
                raise OwnAiError(f"The program didn't start: {e}") from e
            t0 = time.monotonic()
            try:
                while True:
                    try:
                        p.wait(1)
                        break
                    except subprocess.TimeoutExpired:
                        t = time.monotonic() - t0
                        if t > TIMEOUT:
                            raise OwnAiError("Your AI took longer than "
                                             f"{TIMEOUT // 60} minutes, so it was stopped.") from None
                        progress(f"The external AI is working… {t:.0f} s")
            finally:                     # also when ExtraStudio is closed meanwhile
                if p.poll() is None:
                    p.kill()
                    p.wait()
        if p.returncode or not os.path.exists(b):
            with open(said, "rb") as f:
                text = f.read().decode("utf-8", "replace").strip()
            log.error("external AI: exit code %s: %s", p.returncode, text[-4000:])
            raise OwnAiError("Your AI program "
                             + (f"stopped with error {p.returncode}" if p.returncode
                                else "made no picture")
                             + (f":\n{text[-500:]}" if text else "."))
        return _open(b)


# ---- a server on this computer or network ----------------------------------

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None                      # it could lead out of the home network


# no proxy either: the server is on this computer or network
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)


def local_url(text):
    """A tidy base address, refused unless it is on this computer or the local network."""
    text = text.strip().rstrip("/")
    if "://" not in text:
        text = "http://" + text
    try:
        u = urllib.parse.urlsplit(text)
        host, port = u.hostname, u.port
    except ValueError:
        host = None
    if not host or u.scheme not in ("http", "https"):
        raise OwnAiError(f"{text} isn't a server address. Example: {DEFAULT_URL}")
    try:
        found = socket.getaddrinfo(host, port or (443 if u.scheme == "https" else 80),
                                   type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as e:
        raise OwnAiError(f"The server {host} wasn't found.") from e
    if not all(ipaddress.ip_address(f[4][0].split("%")[0]).is_private for f in found):
        raise OwnAiError(f"{host} is on the internet. Cloud AI services don't work yet: the external AI "
                         "has to be on this computer or your home network.")
    return text


def _ask(cfg, path, body=None, timeout=15):
    url = local_url(cfg.url) + path
    req = urllib.request.Request(url, None if body is None else json.dumps(body).encode(),
                                 {"Content-Type": "application/json"})
    try:
        with _opener.open(req, timeout=timeout) as r:
            data = r.read(MAX_REPLY + 1)
        if len(data) > MAX_REPLY:
            raise OwnAiError("The AI server's reply is too large.")
        return json.loads(data)
    except urllib.error.HTTPError as e:
        hint = (" Start Stable Diffusion web UI or Forge with the --api option."
                if e.code == 404 else "")
        raise OwnAiError(f"The AI server answered with error {e.code}.{hint}") from e
    except OSError as e:                 # refused, timed out, dropped
        raise OwnAiError(f"The AI server at {cfg.url} can't be reached: "
                         f"{getattr(e, 'reason', e)}") from e
    except ValueError as e:
        raise OwnAiError("The AI server's reply wasn't understood. ExtraStudio needs one with "
                         "the AUTOMATIC1111 web API.") from e


def server_upscalers(cfg):
    """Names of the upscalers the server offers."""
    got = _ask(cfg, "/sdapi/v1/upscalers")
    try:
        return [u["name"] for u in got if u["name"] != "None"]
    except (TypeError, KeyError) as e:
        raise OwnAiError("The AI server's list of upscalers wasn't understood.") from e


def _server(src, cfg, progress):
    buf = io.BytesIO()
    src.save(buf, "PNG")
    body = {"image": base64.b64encode(buf.getvalue()).decode(), "resize_mode": 0,
            "upscaling_resize": SCALE, "upscaler_1": cfg.upscaler}
    reply = []

    def ask():
        try:
            reply.append((_ask(cfg, "/sdapi/v1/extra-single-image", body, TIMEOUT), None))
        except Exception as e:           # noqa: BLE001  (raised again below)
            reply.append((None, e))

    # on its own thread, so that closing ExtraStudio doesn't wait for the server
    t, t0 = threading.Thread(target=ask, daemon=True), time.monotonic()
    t.start()
    while t.is_alive():
        progress(f"The AI server is working… {time.monotonic() - t0:.0f} s")
        t.join(1)
    got, error = reply[0]
    if error:
        raise error
    try:
        data = base64.b64decode(got["image"].rpartition(",")[2], validate=True)
    except (TypeError, KeyError, AttributeError, binascii.Error) as e:
        raise OwnAiError("The AI server sent no picture back.") from e
    return _open(io.BytesIO(data))
