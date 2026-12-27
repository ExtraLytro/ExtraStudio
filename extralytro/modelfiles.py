"""Known-good AI model files: nothing is opened until its SHA-256 matches.

Loading a tampered model can run code on the PC, even with torch's
weights_only=True (CVE-2025-32434 affects torch 2.4.1, which torch-directml needs).
So each model is tied to one published version, and every file of it is checked each
time, just before torch or transformers opens it. A file that doesn't match is
downloaded once more, then refused.

To move a model to a newer version, change its revision and all its checksums here.
"""
from __future__ import annotations

import hashlib
import logging
import os

log = logging.getLogger("extralytro")

# Hugging Face models: repo -> (commit, {file: sha256})
HUB = {
    "depth-anything/Depth-Anything-V2-Small-hf": (
        "5426e4f0f36572d16453bbda7a8389317b1bef99", {
            "config.json": "c56698d3643dde1f83ea2212759e6b31a22b8f827246a36dd007ee8a22b3ff75",
            "preprocessor_config.json":
                "d41175c0d889477ca8fc67191e540faef14baf6275157b3fdecf78469e6bbf84",
            "model.safetensors":
                "3152477ce0d8d6978d76b995120de97cb5b928701fd0f817769f59e249a16b70"}),
    "depth-anything/Depth-Anything-V2-Base-hf": (
        "b1958afc87fb45a9e3746cb387596094de553ed8", {
            "config.json": "1f616484953fbbddcc14da69ab81ef834fd58c11be04fa2f2eecf5696b2f7389",
            "preprocessor_config.json":
                "d41175c0d889477ca8fc67191e540faef14baf6275157b3fdecf78469e6bbf84",
            "model.safetensors":
                "9996d15c334d264cfcc29f4318d7d3789a006ecc444782c2fb82f7eaa1acb8bf"}),
    "depth-anything/Depth-Anything-V2-Large-hf": (
        "7581137eff8d4e94f6e796d3baea0e9fa79b22d2", {
            "config.json": "0ceca59ffa2350fb7c19e4565e2e5d28e2d491ec296ba91ab8c779474f9a7458",
            "preprocessor_config.json":
                "d41175c0d889477ca8fc67191e540faef14baf6275157b3fdecf78469e6bbf84",
            "model.safetensors":
                "4e01e34ed5549b529b70b92d53226bc370f03041977b390d3dde45d47f516cf9"}),
    "caidas/swin2SR-classical-sr-x2-64": (
        "cee1c923c6a37361c6e5650b65dcf4be821e5d52", {
            "config.json": "11179bdfd48394977f7fe6177b3a87d9c2c6fa2a67a4b3a7376229ca407f0376",
            "preprocessor_config.json":
                "cbc36266fcc93d5bc1e9ca69bcc648ae9d268918ad14cd3507216740f129cc4d",
            "model.safetensors":
                "a515955815ab6dba3a9331d8c75db13a5166a5ffbcebf1a95ab676a5656ac4fb"}),
    # only published in the older pickle format, so the check matters most here
    "caidas/swin2SR-realworld-sr-x4-64-bsrgan-psnr": (
        "bb13f02e45e88d00b6c202b3fbe6a181af144606", {
            "config.json": "1e986fb6d0b6de32bae01a6ccd756e5d8ae1525dcb52f7ee5b2dc7f6132d6365",
            "preprocessor_config.json":
                "cbc36266fcc93d5bc1e9ca69bcc648ae9d268918ad14cd3507216740f129cc4d",
            "pytorch_model.bin":
                "4a5f52a20932085557ed115f87c0ee8385e12f2719108c0dfd38c64aedea4710"}),
}

# DistgSSR weights from the BasicLFSR v1.0 release: file -> sha256
DISTGSSR = {
    "DistgSSR_2xSR_5x5.pth.tar":
        "1d1b6edc8dee563abffacd6cd82563df5e2e6c28966f71a363b838127e9b935b",
    "DistgSSR_4xSR_5x5.pth.tar":
        "43344b5dd830183cae3cc5938c30aa62c742e568fd11dd831a6bbf048540c352",
}


class ModelFileError(RuntimeError):
    """A model file isn't the one ExtraStudio knows."""

    def __init__(self, name):
        super().__init__(f"The AI model file {name} isn't the one ExtraStudio expects, so it "
                         "wasn't opened. The download may be damaged; try again later.")


def matches(path, sha256) -> bool:
    """True if the file exists and has this SHA-256."""
    try:
        with open(path, "rb") as f:
            return hashlib.file_digest(f, "sha256").hexdigest() == sha256
    except FileNotFoundError:
        return False


def hub_model(repo):
    """(folder, use_safetensors) of a checked copy of a Hugging Face model, downloading
    what's missing. Pass both to transformers, so it opens the checked weights."""
    from huggingface_hub import hf_hub_download
    if repo not in HUB:
        raise ValueError(f"unknown AI model {repo}: add it to extralytro/modelfiles.py")
    revision, files = HUB[repo]
    for name, sha in files.items():
        path = hf_hub_download(repo, name, revision=revision)
        if not matches(path, sha):
            log.warning("%s of %s doesn't match its checksum; downloading it again", name, repo)
            path = hf_hub_download(repo, name, revision=revision, force_download=True)
            if not matches(path, sha):
                raise ModelFileError(name)
    return os.path.dirname(path), "model.safetensors" in files
