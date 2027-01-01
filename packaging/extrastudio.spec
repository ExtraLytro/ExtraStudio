# PyInstaller spec for ExtraStudio. Build from the repo root:
#   python -m PyInstaller packaging/extrastudio.spec --noconfirm
# Output: dist/ExtraStudio/ (Windows, Linux) or dist/ExtraStudio.app (macOS).
#
# The bundle is the core app only. torch / transformers are left out on purpose
# (hundreds of MB, and a different build per GPU). The app downloads the set that
# fits the PC when the user asks (extralytro/aiparts.py) and loads it from outside
# the bundle, so the bundle must hold everything those packages expect to find:
# the whole standard library, all of numpy and Pillow, and their version metadata.
# Build with Python 3.12: the downloaded wheels are made for it.
# Depth Anything Base/Large weights (CC-BY-NC) must never be bundled.
import importlib.util
import json
import os
import sys

from PyInstaller.utils.hooks import collect_submodules, copy_metadata

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))
BRAND = os.path.join(ROOT, "studio", "assets", "brand")
sys.path.insert(0, os.path.join(ROOT, "packaging"))
import notices  # noqa: E402

ICON = os.path.join(BRAND, "extrastudio.ico" if sys.platform == "win32" else "png/icon-512.png")


def without_tests(name):
    return not {"tests", "testing", "conftest", "f2py"} & set(name.split("."))


def stdlib_modules():
    """Every standard-library module. PyInstaller only packs what the app imports, but
    the AI parts the app downloads later (torch, transformers) need many more."""
    import pkgutil
    skip = {"test", "idlelib", "tkinter", "_tkinter", "turtle", "turtledemo", "lib2to3",
            "ensurepip", "venv", "pydoc_data", "antigravity", "this", "__phello__"}
    out = []
    for name in sorted(sys.stdlib_module_names - skip):
        try:
            spec = importlib.util.find_spec(name)
        except (ImportError, ValueError):
            continue
        if spec is None:                         # belongs to another OS
            continue
        out.append(name)
        for path in spec.submodule_search_locations or ():
            out += [m.name for m in pkgutil.walk_packages([path], name + ".")
                    if not {"test", "tests", "__main__"} & set(m.name.split("."))]
    return out


def ai_modules():
    """Top-level modules of everything the app may download later."""
    with open(os.path.join(ROOT, "extralytro", "ai_packages.json"), encoding="utf-8") as f:
        targets = json.load(f)["targets"].values()
    names = {p["name"].replace("-", "_") for pkgs in targets for p in pkgs}
    return sorted(names | {"yaml", "functorch", "torchgen", "rocm_sdk"})


a = Analysis(
    [os.path.join(ROOT, "studio", "__main__.py")],
    pathex=[ROOT],
    datas=[(os.path.join(ROOT, "LICENSE"), "."),
           (BRAND, "studio/assets/brand"),
           (os.path.join(ROOT, "extralytro", "third_party", "LICENSE-BasicLFSR.txt"),
            "extralytro/third_party"),
           (os.path.join(ROOT, "extralytro", "ai_packages.json"), "extralytro"),
           (os.path.join(ROOT, "extralytro", "refine.npz"), "extralytro"),
           (os.path.join(ROOT, "extralytro", "dimlight.npz"), "extralytro"),
           (os.path.join(ROOT, "extralytro", "lua"), "extralytro/lua"),
           *copy_metadata("numpy"), *copy_metadata("pillow")],
    hiddenimports=["usb.backend.libusb1", "libusb_package", *stdlib_modules(),
                   *collect_submodules("numpy", filter=without_tests), "numpy.testing",
                   *collect_submodules("PIL")],
    # partial copies of the AI parts' packages would hide the complete ones, and a build
    # from a Python that has them would pick some up
    excludes=[*ai_modules(), "_distutils_hack", "pkg_resources",
              "tkinter", "matplotlib", "IPython", "pytest"],
    noarchive=False,
)
# licence texts for everything collected above, as licenses/ in the bundle
a.datas += [(dest, src, "DATA") for dest, src in notices.collect(
    [name for name, *_ in a.pure] + [name for name, _, kind in a.binaries if kind == "EXTENSION"],
    [(name, src) for name, src, _ in a.binaries],
    os.path.join(workpath, "licenses"), ROOT)]
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="ExtraStudio",
          console=False, icon=ICON)
coll = COLLECT(exe, a.binaries, a.datas, name="ExtraStudio")
if sys.platform == "darwin":
    app = BUNDLE(coll, name="ExtraStudio.app", icon=ICON,
                 bundle_identifier="io.github.extrastudio")
