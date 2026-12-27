"""Licence notices for the packaged app.

The spec calls collect() with what PyInstaller is about to bundle. It writes
licenses/THIRD_PARTY_NOTICES.txt and a folder of licence texts per component, and
stops the build if a bundled Python package has no licence text, so a new dependency
can't slip in without one. Texts that the packages leave out are in packaging/licenses/.
"""
import importlib.metadata as md
import os
import re
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
TEXTS = os.path.join(HERE, "licenses")
ISSUES = "https://github.com/ExtraLytro/ExtraStudio/issues"

OWN = {"studio", "extralytro"}
QT = {"pyside6", "pyside6-addons", "pyside6-essentials", "pyside6-pdf", "pyside6-webengine",
      "shiboken6"}
LICENCE_FILE = re.compile(r"licen[cs]e|copying|notice|authors", re.I)
MICROSOFT = re.compile(r"^(api-ms-win-|ucrtbase|vcruntime|msvcp|concrt)", re.I)
OPENSSL = re.compile(r"^lib(ssl|crypto)", re.I)


def _norm(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def bundled_dists(modules):
    """Installed distributions that own the given module names, by normalised name."""
    owners = md.packages_distributions()
    names = {d for top in {m.split(".")[0] for m in modules} - OWN for d in owners.get(top, ())}
    return {_norm(n): md.distribution(n) for n in names}


def licence_files(dist):
    """The licence texts a distribution was installed with."""
    out = [str(dist.locate_file(f)) for f in dist.files or ()
           if ".dist-info" in str(f) and LICENCE_FILE.search(os.path.basename(str(f)))]
    return [f for f in out if os.path.isfile(f)]


def ffmpeg_version(exe):
    """The version of the ffmpeg program, e.g. "9.0.2-essentials_build-www.gyan.dev"."""
    out = subprocess.run([exe, "-version"], capture_output=True, text=True, timeout=60).stdout
    if "--enable-gpl" not in out:
        raise SystemExit("notices: this ffmpeg isn't a GPL build; update packaging/notices.py")
    return out.split()[2]


def debian_package(path):
    """The Debian/Ubuntu package that installed a file, or None."""
    real = os.path.realpath(path)
    for p in (path, real, re.sub(r"^/usr/lib", "/lib", real), re.sub(r"^/lib", "/usr/lib", real)):
        r = subprocess.run(["dpkg", "-S", p], capture_output=True, text=True)
        if r.returncode == 0:
            return r.stdout.split(":")[0]
    return None


class _Writer:
    def __init__(self, out):
        self.out = out
        self.sections = []
        shutil.rmtree(out, ignore_errors=True)
        os.makedirs(out)

    def add(self, name, text, files=(), folder=None):
        folder = folder or re.sub(r"[^\w.-]+", "-", name)
        listed = []
        for f in files:
            dest = os.path.join(self.out, folder, os.path.basename(f))
            n = 1
            while os.path.exists(dest):              # numpy has many called LICENSE.md
                n += 1
                stem, ext = os.path.splitext(os.path.basename(f))
                dest = os.path.join(self.out, folder, f"{stem}-{n}{ext}")
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            shutil.copyfile(f, dest)
            listed.append("  " + os.path.relpath(dest, self.out).replace(os.sep, "/"))
        body = "\n".join([text.strip(), *(["Licence text:"] + listed if listed else [])])
        self.sections.append(f"{name}\n{'-' * len(name)}\n{body}\n")


def _qt_text(version):
    minor = ".".join(version.split(".")[:2])
    return f"""\
Copyright (C) The Qt Company Ltd. and other contributors.
Used under the GNU Lesser General Public License, version 3 (LGPL-3.0), which adds to the
GNU General Public License, version 3. Unmodified, from the PySide6 packages on pypi.org.
The Qt Virtual Keyboard library, where included, is used under the GPL, version 3.
Qt itself contains other open-source code:
  https://doc.qt.io/qt-6/licenses-used-in-qt.html
Source code:
  Qt: https://download.qt.io/official_releases/qt/{minor}/{version}/single/
  PySide6 and Shiboken6: https://download.qt.io/official_releases/QtForPython/pyside6/
You may replace these libraries with your own build of the same version: they are ordinary
library files in the PySide6 and shiboken6 folders of this program."""


def _ffmpeg_text(version):
    plain = re.match(r"\d+(\.\d+)+", version)
    commit = re.search(r"-g([0-9a-f]{7,40})", version)     # built between two releases
    if commit:
        source = f"https://github.com/FFmpeg/FFmpeg/tree/{commit.group(1)}"
    elif plain:
        source = f"https://ffmpeg.org/releases/ffmpeg-{plain.group()}.tar.xz"
    else:
        raise SystemExit(f"notices: don't know where the source of ffmpeg {version} is")
    lines = ["Copyright (C) the FFmpeg developers. https://ffmpeg.org",
             "Used under the GNU General Public License, version 3 (GPL-3.0). A separate program,",
             "unmodified, from the imageio-ffmpeg package on pypi.org. It includes x264, x265 and",
             'other libraries; run it with "-version" to list them.',
             "Source code:", f"  FFmpeg: {source}"]
    if "gyan.dev" in version and plain:
        lines.append("  This build and its libraries: "
                     f"https://github.com/GyanD/codexffmpeg/releases/tag/{plain.group()}")
    else:
        lines.append("  This build: https://github.com/imageio/imageio-binaries/tree/master/ffmpeg")
    return "\n".join(lines)


def collect(modules, binaries, out, root):
    """Write the notices for a build into the folder `out`.

    modules: names of the bundled Python modules. binaries: (name, source path) pairs.
    Returns [(path inside the bundle, source path)] for the spec to add."""
    w = _Writer(out)
    gpl3 = os.path.join(root, "LICENSE")
    lgpl3, lgpl21, apache = (os.path.join(TEXTS, f) for f in
                             ("LGPL-3.0.txt", "LGPL-2.1.txt", "Apache-2.0.txt"))
    names = [(os.path.basename(n.replace("\\", "/")), src) for n, src in binaries]
    dists = bundled_dists(list(modules))

    pyside = dists.get("pyside6-essentials") or dists.get("pyside6")
    if pyside:
        w.add(f"Qt and PySide6 {pyside.version}", _qt_text(pyside.version), [lgpl3, gpl3], "Qt")
    if "imageio-ffmpeg" in dists:
        import imageio_ffmpeg
        version = ffmpeg_version(imageio_ffmpeg.get_ffmpeg_exe())
        w.add(f"FFmpeg {version}", _ffmpeg_text(version), [gpl3], "FFmpeg")
    if any(n.lower().startswith("libusb") for n, _ in names):
        w.add("libusb", "Copyright (C) the libusb developers. Used under the GNU Lesser General "
              "Public License,\nversion 2.1 or later. Unmodified.\n"
              "Source code: https://github.com/libusb/libusb/releases", [lgpl21])
    if any(OPENSSL.match(n) for n, _ in names):
        w.add("OpenSSL", "Copyright (C) The OpenSSL Project Authors. Apache License 2.0.\n"
              "https://www.openssl.org/source/", [apache])

    py_licence = next((p for p in (os.path.join(sys.base_prefix, "LICENSE.txt"),
                                   os.path.join(os.path.dirname(os.__file__), "LICENSE.txt"))
                       if os.path.isfile(p)), None)
    if not py_licence:
        raise SystemExit("notices: can't find Python's own LICENSE.txt")
    w.add(f"Python {sys.version.split()[0]}",
          "Copyright (C) Python Software Foundation. PSF License. https://www.python.org",
          [py_licence], "Python")

    missing = []
    extra = {}
    for name in ("pyinstaller", "pyinstaller-hooks-contrib"):     # the starter program and hooks
        try:
            extra[name] = md.distribution(name)
        except md.PackageNotFoundError:
            pass
    for key, dist in sorted({**dists, **extra}.items()):
        if key in QT:
            continue
        files = licence_files(dist)
        if not files:
            missing.append(key)
        w.add(f"{dist.metadata['Name']} {dist.version}", f"https://pypi.org/project/{key}/",
              files)
    if missing:
        raise SystemExit("notices: no licence text for " + ", ".join(missing))

    w.add("DistgSSR (from BasicLFSR)", "MIT License. https://github.com/ZhengyuLiang24/BasicLFSR",
          [os.path.join(root, "extralytro", "third_party", "LICENSE-BasicLFSR.txt")], "BasicLFSR")
    if any(MICROSOFT.match(n) for n, _ in names):
        w.add("Microsoft Visual C++ and Universal C runtime",
              "Copyright (C) Microsoft Corporation. Redistributable files, under Microsoft's terms.")

    if sys.platform.startswith("linux"):
        packages = {}
        for n, src in names:
            if src and src.startswith(("/usr/lib", "/lib")):
                packages.setdefault(debian_package(src), []).append(n)
        for n in packages.pop(None, []):
            print("notices: WARNING: no package owns", n)
        for pkg, libs in sorted(packages.items()):
            doc = f"/usr/share/doc/{pkg}/copyright"
            if not os.path.isfile(doc):
                raise SystemExit(f"notices: no copyright file for {pkg}")
            w.add(f"{pkg} (Ubuntu package)", "Files: " + ", ".join(sorted(set(libs))) +
                  "\nSource code: https://packages.ubuntu.com", [doc], "ubuntu-" + pkg)

    shutil.copyfile(gpl3, os.path.join(out, "ExtraStudio-LICENSE.txt"))
    head = f"""\
ExtraStudio: licences
=====================

ExtraStudio is Copyright (C) 2026 the ExtraLytro contributors. It is free software under
the GNU General Public License, version 3 or later (ExtraStudio-LICENSE.txt), and comes
with no warranty. Source code: https://github.com/ExtraLytro/ExtraStudio

This download also contains the work of others, listed below. Every licence text is in
this folder. If a source code link has stopped working, tell us: {ISSUES}

AI parts and AI models are not in this download. If you add them, they come from their
makers, under their makers' licences.

"""
    with open(os.path.join(out, "THIRD_PARTY_NOTICES.txt"), "w", encoding="utf-8") as f:
        f.write(head + "\n".join(w.sections))
    return [(os.path.relpath(os.path.join(d, f), os.path.dirname(out)), os.path.join(d, f))
            for d, _, files in os.walk(out) for f in files]
