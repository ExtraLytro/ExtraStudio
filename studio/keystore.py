"""Keeps the user's keys: one for each online service, one for their own server.

On Windows it is encrypted for this user account (DPAPI) before it goes in the settings, so
another user, or a copied settings file, can't give it away. Elsewhere it is remembered only
until ExtraStudio closes: never written down in the clear.
"""
from __future__ import annotations

import base64
import binascii
import sys

SETTING = "own_ai/key_"                  # and whose
LASTS = sys.platform == "win32"
_now = {}                                # this session's keys, where they can't be stored


def _dpapi(data, lock):
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_char))]

    crypt, kernel = ctypes.WinDLL("crypt32"), ctypes.WinDLL("kernel32")
    fn = crypt.CryptProtectData if lock else crypt.CryptUnprotectData
    fn.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                   ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    fn.restype = wintypes.BOOL
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    buf = ctypes.create_string_buffer(data, len(data))
    src, dst = Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), Blob()
    if not fn(ctypes.byref(src), None, None, None, None, 1, ctypes.byref(dst)):   # 1: no windows
        raise OSError("Windows couldn't protect or read the key")
    try:
        return ctypes.string_at(dst.data, dst.size)
    finally:
        kernel.LocalFree(dst.data)


def save(settings, whose, key):
    _now[whose] = key
    if LASTS:
        settings.setValue(SETTING + whose, base64.b64encode(_dpapi(key.encode(), True)).decode() if key else "")


def load(settings, whose):
    if not LASTS:
        return _now.get(whose, "")
    try:
        kept = settings.value(SETTING + whose)
        return _dpapi(base64.b64decode(kept), False).decode() if kept else ""
    except (OSError, ValueError, TypeError, binascii.Error):
        return ""                        # another account's or a damaged one: ask again
