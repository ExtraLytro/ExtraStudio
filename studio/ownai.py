# Copyright (C) 2027 Makis
# SPDX-License-Identifier: GPL-3.0-or-later
"""External AI: big prints enlarged by an upscaler the user already has, instead of the
built-in one (upscale.py).

Four kinds:
    program   any command-line upscaler that reads one picture file and writes another,
              such as Real-ESRGAN (realesrgan-ncnn-vulkan)
    server    an AI server with the AUTOMATIC1111 web API, such as Stable Diffusion
              web UI or Forge started with --api
    comfyui   a ComfyUI server; only its own nodes are used, with an upscale model it has
    cloud     an online service (cloudai.py)

A server is normally on the user's own computer or home network. One on the internet, like a
cloud service, is used only after the user agreed that photos go there.

ExtraStudio opens no model files for this, so the model checksums (modelfiles.py) don't
apply: the user's own program runs the user's own model. Needs no torch. """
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
import uuid
from dataclasses import dataclass, field, replace

import numpy as np
from PIL import Image

from . import keystore

log = logging.getLogger("extralytro.studio")

OFF, PROGRAM, SERVER, COMFY, CLOUD = "", "program", "server", "comfyui", "cloud"
DEFAULT_ARGS = "-i {input} -o {output} -n realesrgan-x4plus"
DEFAULT_URL = "http://127.0.0.1:7860"
COMFY_URL = "http://127.0.0.1:8188"
TIMEOUT = 30 * 60                        # seconds; a slow processor can need many minutes
MAX_REPLY = 512 << 20                    # bytes
AGENT = "ExtraStudio"                     # some hosts turn Python's own name away
SCALE = 4                                # what an AI is asked for; less for a medium print (upscale.enlarge)


class OwnAiError(RuntimeError):
    """The user's own AI gave no usable picture."""


@dataclass
class OwnAi:
    kind: str = OFF
    program: str = ""
    args: str = DEFAULT_ARGS
    url: str = DEFAULT_URL
    upscaler: str = ""
    service: str = "fal"                 # which of cloudai.SERVICES
    cloud_model: str = ""
    online_ok: str = ""                  # the place on the internet the user agreed to send photos to
    scale: int = SCALE                   # for one export; not kept
    key: str = field(default="", repr=False)      # kept by keystore.py, never in the clear

    @classmethod
    def load(cls, settings):
        c = cls()
        for k, default in vars(cls()).items():
            if k in ("key", "scale"):
                continue
            v = settings.value("own_ai/" + k)
            if v is not None:
                try:
                    setattr(c, k, type(default)(v))
                except ValueError:
                    pass                 # a damaged setting: keep the default
        c.key = keystore.load(settings, c.whose())
        return c

    def save(self, settings):
        for k, v in vars(self).items():
            if k not in ("key", "scale"):
                settings.setValue("own_ai/" + k, v)
        keystore.save(settings, self.whose(), self.key)

    def whose(self) -> str:
        """Which key is meant."""
        return self.service if self.kind == CLOUD else "server"

    def place(self) -> str:
        """The host that pictures are sent to."""
        if self.kind == CLOUD:
            from .cloudai import SERVICES
            return SERVICES[self.service].host if self.service in SERVICES else ""
        if self.kind in (SERVER, COMFY):
            try:
                return urllib.parse.urlsplit(
                    self.url if "://" in self.url else "//" + self.url).hostname or ""
            except ValueError:
                pass
        return ""

    def online(self) -> bool:
        """Whether photos would leave the user's own computers. A server on the internet is
        refused without the user's consent (address()), so that consent is the sign."""
        return self.kind == CLOUD or bool(self.place() and self.online_ok == self.place())

    def ready(self) -> bool:
        return bool(self.kind == PROGRAM and self.program
                    or self.kind in (SERVER, COMFY) and self.url and self.upscaler
                    or self.kind == CLOUD and self.key and self.place()
                    and self.online_ok == self.place())

    def name(self) -> str:
        """Where the work is done, for the user."""
        if self.kind in (SERVER, COMFY):
            return (f"{self.upscaler} on {self.url.partition('://')[2] or self.url}"
                    + (" (online)" if self.online() else ""))
        if self.kind == CLOUD:
            return self.place() + " (online)"
        return os.path.basename(self.program)


def upscale(img01, cfg, progress=None, scale=SCALE):
    """A float RGB picture in [0,1], `scale` times larger. An AI that enlarges by another
    factor is resized to fit, so a print always has the size its name promises."""
    out = run(img01, replace(cfg, scale=scale), progress)
    size = img01.shape[1] * scale, img01.shape[0] * scale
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

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None                      # it could lead out of the home network, or take a key along


# no proxy either: the server is on this computer or network
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect)
_outside = urllib.request.build_opener(NoRedirect)


def clean_key(key):
    """The key, if it can go in a request at all."""
    if not (key.isascii() and key.isprintable()):
        raise OwnAiError("The key has characters that don't belong in it. Copy it again.")
    return key


def _public(host, port):
    try:
        found = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as e:
        raise OwnAiError(f"The server {host} wasn't found.") from e
    return not all(ipaddress.ip_address(f[4][0].split("%")[0]).is_private for f in found)


def address(text, online=False):
    """(tidy base address, whether it is on the internet). Refused if it is, unless `online`;
    then it must be https, so that nobody on the way can see the photo or the key."""
    text = text.strip().rstrip("/")
    bare = "://" not in text
    if bare:
        text = "http://" + text
    try:
        u = urllib.parse.urlsplit(text)
        host, port = u.hostname, u.port
    except ValueError:
        host = None
    if not host or u.scheme not in ("http", "https"):
        raise OwnAiError(f"{text} isn't a server address. Example: {DEFAULT_URL}")
    public = _public(host, port or (443 if u.scheme == "https" else 80))
    if public and not online:
        raise OwnAiError(f"{host} is on the internet. To send photos there, tick “This server is on "
                         "the internet” in Settings → External AI….")
    if public and bare:
        text = "https" + text[4:]
    if public and not text.startswith("https://"):
        raise OwnAiError("A server on the internet needs an address that starts with https://, so that "
                         "nobody on the way can see your photos.")
    return text, public


def _fetch(cfg, path, data=None, kind="application/json", timeout=15):
    """The server's answer, as bytes. `data`: what to send it, `kind`: and of which type."""
    url, public = address(cfg.url, cfg.online())
    headers = {"Content-Type": kind, "User-Agent": AGENT}
    if cfg.key:                          # name:password, or a token
        headers["Authorization"] = ("Basic " + base64.b64encode(cfg.key.encode()).decode()
                                    if ":" in cfg.key else "Bearer " + clean_key(cfg.key))
    req = urllib.request.Request(url + path, data, headers)
    try:
        with (_outside if public else _opener).open(req, timeout=timeout) as r:
            reply = r.read(MAX_REPLY + 1)
    except urllib.error.HTTPError as e:
        hint = ""
        if e.code in (401, 403):
            hint = " It wants a sign-in, or didn't accept yours."
        elif e.code == 404:
            hint = (" Is it really ComfyUI?" if cfg.kind == COMFY else
                    " Start Stable Diffusion web UI or Forge with the --api option.")
        elif cfg.kind == COMFY:
            hint = _comfy_reason(e)
        raise OwnAiError(f"The AI server answered with error {e.code}.{hint}") from e
    except OSError as e:                 # refused, timed out, dropped
        raise OwnAiError(f"The AI server at {cfg.url} can't be reached: "
                         f"{getattr(e, 'reason', e)}") from e
    if len(reply) > MAX_REPLY:
        raise OwnAiError("The AI server's reply is too large.")
    return reply


def _ask(cfg, path, body=None, timeout=15):
    reply = _fetch(cfg, path, None if body is None else json.dumps(body).encode(), timeout=timeout)
    try:
        return json.loads(reply)
    except ValueError as e:
        wanted = "ComfyUI" if cfg.kind == COMFY else "one with the AUTOMATIC1111 web API"
        raise OwnAiError(f"The AI server's reply wasn't understood. ExtraStudio needs {wanted}.") from e


def server_upscalers(cfg):
    """Names of the upscalers the server offers."""
    got = _ask(cfg, "/models/upscale_models" if cfg.kind == COMFY else "/sdapi/v1/upscalers")
    try:
        if cfg.kind == COMFY:
            if not isinstance(got, list):
                raise TypeError(type(got))
            return [str(n) for n in got]
        return [u["name"] for u in got if u["name"] != "None"]
    except (TypeError, KeyError) as e:
        raise OwnAiError("The AI server's list of upscalers wasn't understood.") from e


def _png(src):
    buf = io.BytesIO()
    src.save(buf, "PNG")
    return buf.getvalue()


def _server(src, cfg, progress):
    """Ask on another thread, so that closing ExtraStudio doesn't wait for the server."""
    asks = {SERVER: _a1111, COMFY: _comfy, CLOUD: _cloud}[cfg.kind]
    doing = (f"Being processed online by {cfg.place()}…" if cfg.online() else
             "The AI server is working…")
    reply = []

    def ask():
        try:
            reply.append((asks(src, cfg), None))
        except Exception as e:           # noqa: BLE001  (raised again below)
            reply.append((None, e))

    t, t0 = threading.Thread(target=ask, daemon=True), time.monotonic()
    t.start()
    while t.is_alive():
        progress(f"{doing} {time.monotonic() - t0:.0f} s")
        t.join(1)
    data, error = reply[0]
    if error:
        raise error
    return _open(io.BytesIO(data))


def _cloud(src, cfg):
    from .cloudai import SERVICES
    return SERVICES[cfg.service].enlarge(src, cfg.key, cfg.cloud_model, cfg.scale)


def _a1111(src, cfg):
    got = _ask(cfg, "/sdapi/v1/extra-single-image", {
        "image": base64.b64encode(_png(src)).decode(), "resize_mode": 0,
        "upscaling_resize": cfg.scale, "upscaler_1": cfg.upscaler}, TIMEOUT)
    try:
        return base64.b64decode(got["image"].rpartition(",")[2], validate=True)
    except (TypeError, KeyError, AttributeError, binascii.Error) as e:
        raise OwnAiError("The AI server sent no picture back.") from e


# ComfyUI: hand over the picture, queue a small workflow, wait for it, fetch the result.
# Both pictures go in its temp folder, which it empties by itself, so no photos pile up there.

def _comfy(src, cfg):
    edge = uuid.uuid4().hex
    form = b"".join(
        f'--{edge}\r\nContent-Disposition: form-data; name="{k}"{more}\r\n\r\n'.encode() + v + b"\r\n"
        for k, more, v in (
            ("type", "", b"temp"),
            ("image", f'; filename="extrastudio-{edge}.png"\r\nContent-Type: image/png', _png(src))))
    form += f"--{edge}--\r\n".encode()
    try:
        sent = json.loads(_fetch(cfg, "/upload/image", form, f"multipart/form-data; boundary={edge}", 120))
        job = _ask(cfg, "/prompt", {"prompt": {
            "1": {"class_type": "LoadImage", "inputs": {"image": sent["name"] + " [temp]"}},
            "2": {"class_type": "UpscaleModelLoader", "inputs": {"model_name": cfg.upscaler}},
            "3": {"class_type": "ImageUpscaleWithModel",
                  "inputs": {"upscale_model": ["2", 0], "image": ["1", 0]}},
            "4": {"class_type": "PreviewImage", "inputs": {"images": ["3", 0]}}}})["prompt_id"]
        end = time.monotonic() + TIMEOUT
        while not (done := _ask(cfg, f"/history/{urllib.parse.quote(job)}").get(job)):
            if time.monotonic() > end:
                raise OwnAiError(f"Your AI took longer than {TIMEOUT // 60} minutes.")
            time.sleep(0.5)
        status = done.get("status") or {}
        if status.get("status_str") == "error":
            said = [m[1].get("exception_message", "") for m in status.get("messages", ())
                    if m[0] == "execution_error"]
            raise OwnAiError("ComfyUI couldn't enlarge the picture" + (
                f":\n{said[0].strip()[-500:]}" if said and said[0] else "."))
        pic = done["outputs"]["4"]["images"][0]
        where = urllib.parse.urlencode({k: pic[k] for k in ("filename", "subfolder", "type")})
    except (ValueError, TypeError, KeyError, IndexError, AttributeError) as e:
        raise OwnAiError("ComfyUI sent no picture back.") from e
    return _fetch(cfg, "/view?" + where, timeout=120)


def _comfy_reason(e):
    """Why ComfyUI turned a job down, such as a model it doesn't have."""
    try:
        got = json.loads(e.read(1 << 20))
        said = [x["details"] or x["message"] for n in got["node_errors"].values() for x in n["errors"]]
        return " " + (said or [got["error"]["message"]])[0][:500]
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return ""
