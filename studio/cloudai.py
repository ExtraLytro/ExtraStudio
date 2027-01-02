"""Big prints enlarged by an online service, with the user's own key.

Besides a server of the user's own that is on the internet (ownai.py), this is the only part of
ExtraStudio that sends a photo online. It runs only when the user has agreed to that for this very
service in Settings → External AI… and picked it on the Export tab, which then says so.

There is no common format for this, so each service is a class: where it is, what it promises
about photos, and enlarge(). To add one, write the class and put it in SERVICES.
Written from the services' docs (read 2027-01-02).
"""
from __future__ import annotations

import base64
import io
import json
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

from .ownai import AGENT, MAX_REPLY, SCALE, NoRedirect, OwnAiError, clean_key

TIMEOUT = 10 * 60                        # seconds, with the wait for a free machine

_opener = urllib.request.build_opener(NoRedirect)      # a key goes to its own service only


def _png(src):
    buf = io.BytesIO()
    src.save(buf, "PNG")
    return buf.getvalue()


class Service:
    name = host = api = keys_page = about = ""
    models = ()
    scheme = "Bearer"                    # what goes before the key

    def call(self, key, path, data=None, kind="application/json", method=None, more=()):
        """The service's answer to one request, from JSON. `data`: a dict, or bytes of `kind`."""
        if isinstance(data, dict):
            data = json.dumps(data).encode()
        req = urllib.request.Request(self.api + path, data, {
            "Authorization": f"{self.scheme} {clean_key(key)}", "Content-Type": kind,
            "User-Agent": AGENT, **dict(more)}, method=method)
        try:
            with _opener.open(req, timeout=120) as r:
                return json.loads(r.read(MAX_REPLY) or b"null")
        except urllib.error.HTTPError as e:
            raise OwnAiError(self.why(e)) from e
        except OSError as e:
            raise OwnAiError(f"{self.name} can't be reached: {getattr(e, 'reason', e)}") from e
        except ValueError as e:
            raise OwnAiError(f"{self.name}'s reply wasn't understood.") from e

    def why(self, e):
        try:
            said = json.loads(e.read(1 << 20))["detail"]
            said = said if isinstance(said, str) else said[0]["msg"]
        except (OSError, ValueError, TypeError, KeyError, IndexError):
            said = ""
        text = {401: f"{self.name} didn't accept your key.",
                402: f"{self.name} says your account has no credit.",
                403: f"{self.name} refused. Check your key, and that your account has credit.",
                429: f"{self.name} is busy or your limit is reached. Try again later."}.get(
                    e.code, f"{self.name} answered with error {e.code}.")
        return f"{text} ({said[:300]})" if said else text

    def wait(self, ask, done):
        """Ask again and again until done(answer)."""
        end = time.monotonic() + TIMEOUT
        while not done(now := ask()):
            if time.monotonic() > end:
                raise OwnAiError(f"{self.name} took longer than {TIMEOUT // 60} minutes.")
            time.sleep(1)
        return now

    def download(self, url):
        """The finished picture. Its address needs no key, so it gets none."""
        if url.startswith("data:"):
            return base64.b64decode(url.partition(",")[2])
        if not url.startswith(("https://", self.api + "/")):
            raise OwnAiError(f"{self.name} gave an unsafe address for the result.")
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": AGENT}),
                                        timeout=120) as r:
                data = r.read(MAX_REPLY + 1)
        except OSError as e:
            raise OwnAiError(f"The result couldn't be downloaded from {self.name}: {e}") from e
        if len(data) > MAX_REPLY:
            raise OwnAiError(f"{self.name}'s picture is too large.")
        return data

    def enlarge(self, src, key, model, scale=SCALE):
        """The enlarged picture of `src` (a PIL image), as the bytes of a picture file."""
        try:
            return self.download(self.run(src, key, model if model in self.models else self.models[0],
                                          scale))
        except (KeyError, TypeError, ValueError, AttributeError, IndexError) as e:
            raise OwnAiError(f"{self.name} sent no picture back.") from e

    def run(self, src, key, model, scale):
        """Have `src` enlarged; the address of the result."""
        raise NotImplementedError


class Fal(Service):
    name, host, api = "fal.ai", "fal.ai", "https://queue.fal.run"
    keys_page = "https://fal.ai/dashboard/keys"
    models = ("RealESRGAN_x4plus", "RealESRGAN_x4_v3")
    scheme = "Key"
    about = ("ExtraStudio asks fal.ai not to keep the photo and to delete the result after an hour, but "
             "can't check that it does.")

    def run(self, src, key, model, scale):
        # inside the request, so that no separate copy goes to its file storage
        picture = "data:image/png;base64," + base64.b64encode(_png(src)).decode()
        job = self.call(key, "/fal-ai/esrgan", {
            "image_url": picture, "scale": scale, "model": model, "output_format": "png"}, more={
                "X-Fal-Store-IO": "0",   # it would keep the request for months
                "X-Fal-Object-Lifecycle-Preference": '{"expiration_duration_seconds": 3600}'})
        # our own address, not the one in the reply: the key goes with it
        at = "/fal-ai/esrgan/requests/" + urllib.parse.quote(job["request_id"], safe="")
        now = self.wait(lambda: self.call(key, at + "/status"), lambda a: a["status"] == "COMPLETED")
        if now.get("error"):
            raise OwnAiError(f"fal.ai couldn't enlarge the picture: {str(now['error'])[:500]}")
        return self.call(key, at)["image"]["url"]


class Replicate(Service):
    name, host, api = "Replicate", "replicate.com", "https://api.replicate.com"
    keys_page = "https://replicate.com/account/api-tokens"
    models = ("nightmareai/real-esrgan",)
    about = ("ExtraStudio deletes the uploaded photo when the picture is done. Replicate says it deletes "
             "the rest after an hour; ExtraStudio can't check that.")

    def run(self, src, key, model, scale):
        # a model that isn't one of Replicate's "official" ones is called by its version
        version = self.call(key, "/v1/models/" + model)["latest_version"]["id"]
        edge = uuid.uuid4().hex
        form = (f'--{edge}\r\nContent-Disposition: form-data; name="content"; filename="photo.png"\r\n'
                "Content-Type: image/png\r\n\r\n").encode() + _png(src) + f"\r\n--{edge}--\r\n".encode()
        sent = self.call(key, "/v1/files", form, f"multipart/form-data; boundary={edge}")
        try:
            job = self.call(key, "/v1/predictions", {"version": version, "input": {
                "image": sent["urls"]["get"], "scale": scale, "face_enhance": False}})
            at = "/v1/predictions/" + urllib.parse.quote(job["id"], safe="")
            now = self.wait(lambda: self.call(key, at),
                            lambda a: a["status"] not in ("starting", "processing"))
            if now["status"] != "succeeded":
                raise OwnAiError("Replicate couldn't enlarge the picture: "
                                 f"{str(now.get('error') or now['status'])[:500]}")
            out = now["output"]
            return out if isinstance(out, str) else out[0]
        finally:
            try:
                self.call(key, "/v1/files/" + urllib.parse.quote(sent["id"], safe=""), method="DELETE")
            except OwnAiError:
                pass                     # the picture matters more; Replicate lists it under Files


SERVICES = {"fal": Fal(), "replicate": Replicate()}
