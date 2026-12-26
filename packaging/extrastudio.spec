# PyInstaller spec for ExtraStudio. Build from the repo root:
#   python -m PyInstaller packaging/extrastudio.spec --noconfirm
# Output: dist/ExtraStudio/ (Windows, Linux) or dist/ExtraStudio.app (macOS).
#
# The bundle is the core app only. torch / transformers are left out on purpose
# (hundreds of MB, and a different build per GPU), so AI depth and upscaling
# show as unavailable; install from source (setup.bat / setup.sh) for those.
# Depth Anything Base/Large weights (CC-BY-NC) must never be bundled.
import os
import sys

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))
BRAND = os.path.join(ROOT, "studio", "assets", "brand")
ICON = os.path.join(BRAND, "extrastudio.ico" if sys.platform == "win32" else "png/icon-512.png")

a = Analysis(
    [os.path.join(ROOT, "studio", "__main__.py")],
    pathex=[ROOT],
    datas=[(os.path.join(ROOT, "LICENSE"), "."),
           (BRAND, "studio/assets/brand"),
           (os.path.join(ROOT, "extralytro", "third_party", "LICENSE-BasicLFSR.txt"),
            "extralytro/third_party"),
           (os.path.join(ROOT, "extralytro", "lua"), "extralytro/lua")],
    hiddenimports=["usb.backend.libusb1", "libusb_package"],
    excludes=["torch", "torchvision", "torch_directml", "transformers", "einops",
              "tkinter", "matplotlib", "IPython", "pytest"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="ExtraStudio",
          console=False, icon=ICON)
coll = COLLECT(exe, a.binaries, a.datas, name="ExtraStudio")
if sys.platform == "darwin":
    app = BUNDLE(coll, name="ExtraStudio.app", icon=ICON,
                 bundle_identifier="io.github.extrastudio")
