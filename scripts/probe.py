"""First-contact probe for the real camera. All steps are non-destructive.

Run with the camera powered on and this PC joined to its Wi-Fi (default
10.100.1.1). Nothing here writes to flash or storage.

    python scripts/probe.py            # full probe
    python scripts/probe.py --no-lua   # skip the Lua test

It will: read camera info, unlock, print `ver`, try `rfilua3 print(_VERSION)`,
list the camera filesystem root, and look for menu.lua. Output is also saved to
extralytro.log.
"""
import argparse
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from extralytro import LytroClient  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("-a", "--address", default="10.100.1.1")
    ap.add_argument("-p", "--port", type=int, default=5678)
    ap.add_argument("--no-lua", action="store_true")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()

    with LytroClient(host=args.address, port=args.port, verbose=args.verbose) as cam:
        print("== camera info ==")
        info = cam.info()
        for k, v in info.items():
            print(f"  {k}: {v}")

        print("== unlocking ==")
        cam.unlock()
        print("  unlocked")

        print("== ver ==")
        print(cam.shell("ver"))

        print("== cpu ==")
        print(cam.shell("cpu"))

        if not args.no_lua:
            print("== lua: print(_VERSION) ==")
            print(cam.lua("print(_VERSION)"))
            print("== lua: list globals count ==")
            print(cam.lua('local n=0 for k in pairs(_G) do n=n+1 end print("globals",n)'))

        print("== filesystem root (dir) ==")
        print(cam.shell("dir"))

        print("== look for menu.lua (rfiopenfiles + dir variants) ==")
        for path in ("dir /", "cd I:", "dir"):
            try:
                print(f"-- {path}")
                print(cam.shell(path))
            except Exception as e:
                print("   (skipped:", e, ")")

    print("\nDone. See extralytro.log for the full transcript.")


if __name__ == "__main__":
    main()
