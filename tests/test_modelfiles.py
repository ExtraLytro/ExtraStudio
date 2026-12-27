"""AI model files are only opened when their checksum matches. No network or torch.

    .venv/Scripts/python tests/test_modelfiles.py
"""
import hashlib
import os
import sys
import tempfile
import types
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from extralytro import modelfiles as M
from extralytro import monodepth, superres
from studio import upscale

REPO = "test/model"


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _hub(root, served):
    """Run hub_model against a fake Hugging Face cache. `served`: what each download of
    the weights returns, in order. Returns (result or exception, calls)."""
    calls = []

    def hf_hub_download(repo, name, revision=None, force_download=False):
        calls.append((name, revision, force_download))
        path = os.path.join(root, name)
        with open(path, "wb") as f:
            f.write(b"{}" if name == "config.json" else served.pop(0))
        return path

    fake = types.ModuleType("huggingface_hub")
    fake.hf_hub_download = hf_hub_download
    real = sys.modules.get("huggingface_hub")
    sys.modules["huggingface_hub"] = fake
    M.HUB[REPO] = ("abc123", {"config.json": _sha(b"{}"), "model.safetensors": _sha(b"good")})
    try:
        return M.hub_model(REPO), calls
    except M.ModelFileError as e:
        return e, calls
    finally:
        del M.HUB[REPO]
        if real is None:
            del sys.modules["huggingface_hub"]
        else:
            sys.modules["huggingface_hub"] = real


def test_good_model_is_used_at_its_pinned_version():
    with tempfile.TemporaryDirectory() as d:
        res, calls = _hub(d, [b"good"])
        assert res == (d, True)
        assert calls == [("config.json", "abc123", False), ("model.safetensors", "abc123", False)]


def test_damaged_model_is_downloaded_once_more():
    with tempfile.TemporaryDirectory() as d:
        res, calls = _hub(d, [b"damaged", b"good"])
        assert res == (d, True) and calls[-1] == ("model.safetensors", "abc123", True)


def test_tampered_model_is_refused():
    with tempfile.TemporaryDirectory() as d:
        res, calls = _hub(d, [b"evil", b"evil"])
        assert isinstance(res, M.ModelFileError) and len(calls) == 3


def test_unknown_model_is_refused():
    fake = types.ModuleType("huggingface_hub")
    fake.hf_hub_download = None
    real = sys.modules.get("huggingface_hub")
    sys.modules["huggingface_hub"] = fake
    try:
        M.hub_model("someone/else")
    except ValueError:
        return
    finally:
        if real is None:
            del sys.modules["huggingface_hub"]
        else:
            sys.modules["huggingface_hub"] = real
    raise AssertionError("a model with no known checksums must not load")


def test_every_model_the_app_offers_has_checksums():
    repos = [repo for repo, _ in upscale.MODELS.values()] + list(monodepth.MODELS.values())
    for repo in repos:
        revision, files = M.HUB[repo]
        assert len(revision) == 40 and "config.json" in files
        assert all(len(sha) == 64 for sha in files.values())
    for scale in (2, 4):
        assert f"DistgSSR_{scale}xSR_5x5.pth.tar" in M.DISTGSSR


def test_distgssr_weights_are_checked():
    name = "DistgSSR_2xSR_5x5.pth.tar"
    served = []
    real = (superres.USER_MODELS, superres._MODELS, M.DISTGSSR[name], urllib.request.urlretrieve)

    def urlretrieve(url, dst):
        with open(dst, "wb") as f:
            f.write(served.pop(0))

    with tempfile.TemporaryDirectory() as d:
        try:
            superres.USER_MODELS, superres._MODELS = os.path.join(d, "a"), os.path.join(d, "b")
            M.DISTGSSR[name] = _sha(b"good")
            urllib.request.urlretrieve = urlretrieve
            dst = os.path.join(superres.USER_MODELS, name)

            served[:] = [b"evil"]
            try:
                superres._weights_path(2)
                raise AssertionError("tampered weights must not be used")
            except M.ModelFileError:
                assert os.listdir(superres.USER_MODELS) == []       # and not kept

            served[:] = [b"good"]
            assert superres._weights_path(2) == dst and superres.weights_available(2)
            assert superres._weights_path(2) == dst and served == []  # no second download

            with open(dst, "wb") as f:                                # changed afterwards
                f.write(b"evil")
            assert not superres.weights_available(2)
            served[:] = [b"good"]
            assert superres._weights_path(2) == dst and superres.weights_available(2)
        finally:
            (superres.USER_MODELS, superres._MODELS, M.DISTGSSR[name],
             urllib.request.urlretrieve) = real


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print("PASS", fn.__name__)
    print("\nall", len(fns), "tests passed")
