"""App-wide log: ~/.extralytro/studio.log (rotated), plus uncaught errors.

The packaged app and pythonw have no console, so without this a tester's error
leaves no trace. Everything stays on this PC; nothing is sent anywhere.
"""
from __future__ import annotations
import faulthandler
import logging
import logging.handlers
import os
import platform
import sys
import threading

LOG_DIR = os.path.join(os.path.expanduser("~"), ".extralytro")
log = logging.getLogger("extralytro.studio")
_crash_file = None                       # faulthandler needs it kept open


def setup(version, folder=LOG_DIR):
    """Start logging. Returns the log file's path, or None if it can't be written."""
    global _crash_file
    root = logging.getLogger()
    path = os.path.join(folder, "studio.log")
    try:
        os.makedirs(folder, exist_ok=True)
        h = logging.handlers.RotatingFileHandler(path, maxBytes=2_000_000, backupCount=3,
                                                 encoding="utf-8")
        _crash_file = open(os.path.join(folder, "crash.log"), "a", encoding="utf-8")
        faulthandler.enable(_crash_file)
    except OSError:
        return None
    h.setLevel(logging.INFO)
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root.addHandler(h)
    logging.getLogger("extralytro").setLevel(logging.INFO)

    def uncaught(kind, value, tb):
        log.critical("uncaught error", exc_info=(kind, value, tb))
        if sys.__excepthook__ and sys.stderr:
            sys.__excepthook__(kind, value, tb)

    sys.excepthook = uncaught
    threading.excepthook = lambda a: uncaught(a.exc_type, a.exc_value, a.exc_traceback)
    log.info("ExtraStudio %s, Python %s, %s, packaged=%s", version,
             platform.python_version(), platform.platform(), bool(getattr(sys, "frozen", False)))
    return path
