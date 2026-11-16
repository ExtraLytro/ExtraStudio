"""Device-selection tests (needs torch; skips if absent)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def test_get_device_auto_and_describe():
    try:
        import torch  # noqa: F401
    except Exception:
        print("SKIP test_get_device (no torch)")
        return
    from extralytro import device
    dev = device.get_device("auto")
    assert dev is not None
    desc = device.describe(dev)
    assert isinstance(desc, str) and desc


def test_get_device_cpu_always_works():
    try:
        import torch  # noqa: F401
    except Exception:
        print("SKIP test_get_device_cpu (no torch)")
        return
    from extralytro import device
    dev = device.get_device("cpu")
    assert str(dev) == "cpu"


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print("PASS", fn.__name__)
    print("device tests done")
