"""Big prints enlarged online, by Real-ESRGAN at fal.ai, with the user's own key.

The only part of ExtraStudio that sends a photo over the internet. It runs only when the user
has agreed to that in Settings → External AI… and picked it on the Export tab, which then says
so. Written from fal.ai's docs (read 2027-01-02).

fal.ai is asked not to keep the request (it would for months) and to delete the result after
an hour. Its docs don't promise that nothing else is kept, so neither do we.
"""
from __future__ import annotations

import base64
import io
import json
import time
import urllib.error
import urllib.parse
import urllib.request

from .ownai import MAX_REPLY, SCALE, OwnAiError

NAME = "fal.ai"
API = "https://queue.fal.run"
MODEL = "fal-ai/esrgan"
KEYS_PAGE = "https://fal.ai/dashboard/keys"
CHOICES = ["RealESRGAN_x4plus", "RealESRGAN_x4_v3"]
TIMEOUT = 10 * 60                        # seconds, with the wait for a free machine


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None                      # the key goes to fal.ai and nowhere else


_opener = urllib.request.build_opener(_NoRedirect)


def _call(key, path, body=None):
    headers = {"Authorization": "Key " + key, "Content-Type": "application/json"}
    if body is not None:
        headers["X-Fal-Store-IO"] = "0"
        headers["X-Fal-Object-Lifecycle-Preference"] = '{"expiration_duration_seconds": 3600}'
    req = urllib.request.Request(f"{API}/{MODEL}{path}", None if body is None else json.dumps(body).encode(),
                                 headers)
    try:
        with _opener.open(req, timeout=120) as r:
            return json.loads(r.read(MAX_REPLY))
    except urllib.error.HTTPError as e:
        raise OwnAiError(_why(e)) from e
    except OSError as e:
        raise OwnAiError(f"{NAME} can't be reached: {getattr(e, 'reason', e)}") from e
    except ValueError as e:
        raise OwnAiError(f"{NAME}'s reply wasn't understood.") from e


def _why(e):
    try:
        said = json.loads(e.read(1 << 20))["detail"]
        said = said if isinstance(said, str) else said[0]["msg"]
    except (OSError, ValueError, TypeError, KeyError, IndexError):
        said = ""
    text = {401: f"{NAME} didn't accept your key.",
            403: f"{NAME} refused. Check your key, and that your account has credit.",
            429: f"{NAME} is busy or your limit is reached. Try again later."}.get(
                e.code, f"{NAME} answered with error {e.code}.")
    return f"{text} ({said[:300]})" if said else text


def enlarge(src, cfg):
    """The enlarged picture of `src` (a PIL image), as the bytes of a PNG."""
    try:
        cfg.key.encode("latin-1")
        if not cfg.key.isprintable():
            raise ValueError
    except ValueError as e:
        raise OwnAiError("The key has characters that don't belong in it. Copy it again.") from e
    buf = io.BytesIO()
    src.save(buf, "PNG")
    # inside the request, so that no separate copy is uploaded to fal.ai's file storage
    picture = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
    try:
        job = _call(cfg.key, "", {"image_url": picture, "scale": SCALE, "model": cfg.cloud_model,
                                  "output_format": "png"})
        # its own address, not the one in the reply: the key goes with it
        path = "/requests/" + urllib.parse.quote(job["request_id"], safe="")
        end = time.monotonic() + TIMEOUT
        while (now := _call(cfg.key, path + "/status"))["status"] != "COMPLETED":
            if time.monotonic() > end:
                raise OwnAiError(f"{NAME} took longer than {TIMEOUT // 60} minutes.")
            time.sleep(1)
        if now.get("error"):
            raise OwnAiError(f"{NAME} couldn't enlarge the picture: {str(now['error'])[:500]}")
        url = _call(cfg.key, path)["image"]["url"]
        if url.startswith("data:"):
            return base64.b64decode(url.partition(",")[2])
        if not url.startswith(("https://", API)):
            raise OwnAiError(f"{NAME} gave an unsafe address for the result.")
    except (KeyError, TypeError, ValueError, AttributeError) as e:
        raise OwnAiError(f"{NAME} sent no picture back.") from e
    try:
        with urllib.request.urlopen(url, timeout=120) as r:        # no key needed
            data = r.read(MAX_REPLY + 1)
    except OSError as e:
        raise OwnAiError(f"The result couldn't be downloaded from {NAME}: {e}") from e
    if len(data) > MAX_REPLY:
        raise OwnAiError(f"{NAME}'s picture is too large.")
    return data
