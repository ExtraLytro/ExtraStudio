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


def test_picks_the_graphics_card():
    """Stand-ins for torch: several GPUs, Intel's, and a setting from an old version."""
    from types import SimpleNamespace as N
    from extralytro import device
    cards = [N(is_integrated=True, total_memory=32 << 30, name="780M"),
             N(is_integrated=False, total_memory=8 << 30, name="RX 7700S")]

    def fake(cuda=0, xpu=False):
        return N(device=lambda t, index=None: N(type=t, index=index), version=N(hip="7"),
                 cuda=N(is_available=lambda: cuda > 0, device_count=lambda: cuda,
                        get_device_properties=lambda i: cards[i],
                        get_device_name=lambda i: cards[i].name,
                        get_device_capability=lambda i: (11, 0)),
                 xpu=N(is_available=lambda: xpu, get_device_name=lambda i: "Arc B580"),
                 backends=N(cudnn=N(enabled=True)))
    old = sys.modules.get("torch")
    try:
        sys.modules["torch"] = fake(cuda=2)
        assert device.get_device().index == 1
        assert device.get_device("directml").type == "cuda"
        assert not sys.modules["torch"].backends.cudnn.enabled    # MIOpen, on AMD
        assert device.describe(device.get_device()) == "ROCm: RX 7700S"
        sys.modules["torch"] = fake(cuda=1)
        assert device.get_device().index is None
        sys.modules["torch"] = fake(xpu=True)
        assert device.get_device().type == "xpu"
        assert ("xpu", "XPU: Arc B580") in device.available_devices()
        sys.modules["torch"] = fake()
        assert device.get_device().type == "cpu"
    finally:
        if old is None:
            sys.modules.pop("torch", None)
        else:
            sys.modules["torch"] = old


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print("PASS", fn.__name__)
    print("device tests done")
