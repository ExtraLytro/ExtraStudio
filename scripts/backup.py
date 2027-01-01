"""Back up everything off the camera over Wi-Fi: all DCIM captures, every file in
the I: root (logs, crash dumps), and every file on the A:/B:/C: drives, including
this camera's per-unit calibration. Resumable: files already saved are skipped.
Same code as Studio's "Back up everything" (extralytro.camops.backup_all).

    .venv/Scripts/python scripts/backup.py --out backups/<serial>

The LOAD_CALIBRATION "calibration.bin" request is not used: it crashes the camera
on fw 1.0a208. Copying the calibration files covers it.
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from extralytro import LytroClient, camops  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("-a", "--address", default="10.100.1.1")
    ap.add_argument("--out", default="backups/camera")
    ap.add_argument("--no-system", action="store_true",
                    help="skip the A:/B:/C: system files (calibration, device configs)")
    args = ap.parse_args()

    def on_capture(i, n, cap, res):
        print(f"[{i}/{n}] {cap.key}: " + ", ".join(f"{e}:{s}" for e, (s, _) in res.items()))

    system = []

    def on_system(i, n, path, status):
        system.append(status)
        print(f"[sys {i}/{n}] {path:36} {status}")

    with LytroClient(host=args.address, keepalive=True) as cam:
        cam.unlock()
        cam.read_uart()
        camops.set_idle_timeout(cam, False)      # keep Wi-Fi up for the whole backup
        try:
            caps, total = camops.backup_all(cam, args.out, progress=on_capture,
                                            system=not args.no_system,
                                            system_progress=on_system)
        finally:
            camops.set_idle_timeout(cam, True)
    print(f"\n{len(caps)} captures, {total / 1e6:.1f} MB new, saved to {args.out}")
    if system:
        print(camops.system_summary(system))


if __name__ == "__main__":
    main()
