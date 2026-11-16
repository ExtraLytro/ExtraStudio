"""Back up everything off the camera: all DCIM captures, the root logs, and the
per-unit calibration blob. Resumable (skips files already saved at the right
size) and retries transient ContentLength=0 / short reads.

    .venv/Scripts/python scripts/backup.py --out backups/<serial>

Firmware CODE is stock (we already have 1.0a208-u.bin, which matches this unit),
so this does not dump flash. The per-unit value is the calibration, which is
saved here (calibration.bin + each capture's .TXT).
"""
import argparse
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from extralytro import LytroClient, capture as cap, protocol as P  # noqa: E402

DIR_RE = re.compile(r"([A-Za-z0-9_]+\.[A-Za-z0-9]+)\s+\([^)]*\)\s+(\d+)")
_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_TC = re.compile(r"\[\d{8}\.\d{6}\]")


def list_folder(cam, folder):
    """Return [(name, size), ...] for a DCIM subfolder via `dir`.

    The monitor's `dir` output arrives over the UART interleaved with ANSI colour
    codes and timecodes; strip them before parsing or the filenames come back
    garbled (e.g. a leading "\x1b[m"). Names are deduped keeping the max size seen.
    """
    txt = cam.shell(f"dir DCIM\\{folder}")
    txt = _TC.sub("", _ANSI.sub("", txt))
    seen = {}
    for m in DIR_RE.finditer(txt):
        name, size = m.group(1), int(m.group(2))
        if name in (".", "..") or "." not in name:
            continue
        seen[name] = max(seen.get(name, 0), size)
    return sorted(seen.items())


def fetch(cam, cam_path, dst, expect=None, retries=3):
    if expect is not None and os.path.exists(dst) and os.path.getsize(dst) == expect:
        return "skip", expect
    for attempt in range(retries):
        try:
            n = cap.download_path(cam, cam_path, dst)
            if expect is None or n == expect:
                return ("ok" if attempt == 0 else "ok-retry"), n
        except Exception as e:                       # noqa: BLE001
            last = e
            time.sleep(0.5)
    return "FAIL", 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("-a", "--address", default="10.100.1.1")
    ap.add_argument("--out", default="backups/camera")
    ap.add_argument("--folders", nargs="*", default=["100PHOTO", "101PHOTO"])
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)

    t0 = time.time()
    total_bytes = 0
    with LytroClient(host=args.address, keepalive=True) as cam:
        cam.unlock()
        cam.read_uart()

        # 1) captures
        for folder in args.folders:
            items = list_folder(cam, folder)
            print(f"[{folder}] {len(items)} files")
            dst_dir = os.path.join(args.out, folder)
            for name, size in items:
                cam_path = f"I:\\DCIM\\{folder}\\{name}"
                status, n = fetch(cam, cam_path, os.path.join(dst_dir, name), expect=size)
                total_bytes += n if status.startswith("ok") else 0
                print(f"  {name:20} {size:>10}  {status}")

        # 2) root logs
        for name, size in (("RTCERROR.LOG", None), ("CRASH000.LOG", None)):
            status, n = fetch(cam, f"I:\\{name}", os.path.join(args.out, name))
            print(f"[root] {name}: {status} ({n} bytes)")

        # 3) per-unit calibration blob (LOAD_CALIBRATION 0xC2/0x06), best-effort.
        #    Each capture's .TXT already carries the MLA + colour calibration, so
        #    this is a nice-to-have; retry a couple of times then move on.
        if not os.path.exists(os.path.join(args.out, "calibration.bin")):
            for attempt in range(3):
                try:
                    n = cap.download_calibration(
                        cam, os.path.join(args.out, "calibration.bin"))
                    print(f"[calib] calibration.bin: {n} bytes")
                    break
                except Exception as e:                # noqa: BLE001
                    print(f"[calib] attempt {attempt} failed: {e}")
                    time.sleep(0.5)

        # 4) settings (QUERY SETTINGS 0x0a), best-effort
        try:
            m = cam._transact(P.Message(P.CMD_QUERY, P.QUERY_SETTINGS, length=0xFFFF))
            if m.payload:
                open(os.path.join(args.out, "settings.bin"), "wb").write(m.payload)
                print(f"[settings] settings.bin: {len(m.payload)} bytes")
        except Exception as e:                        # noqa: BLE001
            print(f"[settings] skipped: {e}")

    print(f"\nDONE: {total_bytes/1e6:.1f} MB in {time.time()-t0:.0f}s -> {args.out}")


if __name__ == "__main__":
    main()
