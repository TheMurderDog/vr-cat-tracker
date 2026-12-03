"""Detection runs in its own thread: a slow one doesn't hold up the main loop, and it says how long it waits.
No cameras or graphics card needed: python tests/test_detect_loop.py from engine/ (or pytest)."""

import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cat_tracker.detect_loop import DetectLoop  # noqa: E402
from cat_tracker.health import Health  # noqa: E402


def wait_for(loop, s=2.0):
    end = time.monotonic() + s
    while time.monotonic() < end:
        r = loop.take()
        if r is not None:
            return r
        time.sleep(0.005)
    raise AssertionError("no result")


def test_result_comes_back_with_its_pictures():
    loop = DetectLoop(lambda frames: [f * 2 for f in frames])
    assert loop.idle()
    items = [(1, 0, 0), (2, 0, 0)]
    loop.submit(items, extra="stale")
    got_items, extra, boxes, err, ms = wait_for(loop)
    assert got_items is items and extra == "stale" and boxes == [2, 4] and err is None and ms >= 0
    assert loop.idle() and loop.waiting() == 0.0
    loop.close()


def test_slow_detection_doesnt_block_and_is_measured():
    gate = threading.Event()
    loop = DetectLoop(lambda frames: gate.wait(5) and frames)
    loop.submit([(0, 0, 0)])
    t = time.monotonic()
    assert loop.take() is None, "not done yet: the main loop carries on"
    assert time.monotonic() - t < 0.05
    time.sleep(0.2)
    assert not loop.idle()
    assert loop.waiting() >= 0.19
    try:
        loop.submit([(0, 0, 0)])
        raise AssertionError("only one detection at a time")
    except RuntimeError:
        pass
    gate.set()
    wait_for(loop)
    assert loop.idle()
    loop.close()


def test_error_is_handed_back_not_raised():
    def boom(frames):
        raise ValueError("CUDA out of memory")
    loop = DetectLoop(boom)
    loop.submit([(0, 0, 0)])
    _, _, boxes, err, _ = wait_for(loop)
    assert boxes is None and isinstance(err, ValueError)
    loop.submit([(0, 0, 0)])  # and it keeps going
    assert isinstance(wait_for(loop)[3], ValueError)
    loop.close()


def test_health_notice_while_waiting():
    h = Health({"detector_wait_s": 2.0}, ["North", "South"])
    h.detector_waiting(10.0, 100.0)  # before the first detection finished: the card warms up, a longer limit
    assert h.message(100.0) is None
    h.detector_time(30.0, 100.0)
    h.detector_waiting(1.0, 101.0)
    assert h.message(101.0) is None
    h.detector_waiting(2.5, 102.0)
    msg = h.message(102.0)
    assert msg and msg[0] == "detector_wait"
    h.detector_waiting(0.0, 103.0)
    assert h.message(103.0) is None
    h2 = Health({}, ["North"])
    h2.detector_waiting(25.0, 25.0)
    assert h2.message(25.0)[0] == "detector_wait", "even the first detection gets a limit"

    assert h2.detector_stuck()
    h2.detector_waiting(0.0, 26.0)
    assert not h2.detector_stuck()


def _run_module():
    """cat_tracker.run, with a stand-in for openvr where SteamVR isn't installed (the cloud test machine)."""
    import types
    ovr = sys.modules.setdefault("openvr", types.ModuleType("openvr"))
    if not hasattr(ovr, "error_code"):
        ovr.error_code = types.SimpleNamespace(OverlayError=type("OverlayError", (Exception,), {}))
    if getattr(ovr, "__file__", None) is None:  # the stand-in: any other constant reads as a number

        def constant(name):
            if name.startswith("__"):
                raise AttributeError(name)
            return 0
        ovr.__getattr__ = constant
    from cat_tracker import run
    return run


def test_log_lines_before_the_first_detection_finishes():
    """A first detection slower than the 5 s log interval: no pictures and no times yet. That used to stop
    the tracker (colours of no pictures); now it's one line saying so."""
    import numpy as np
    run = _run_module()
    empty = {"n": 0, "det_ms": [], "views": [], "seen": 0, "how": {}}
    lines = run.summary_lines(empty, None, ["North", "South"], 5.2, 6.1)
    assert len(lines) == 1 and "no detection finished" in lines[0] and "6.1 s" in lines[0]
    pics = [(np.full((16, 16, 3), 100, np.uint8), 0, 0), (np.full((16, 16, 3), 90, np.uint8), 0, 0)]
    busy = {"n": 10, "det_ms": [30.0] * 10, "views": [2] * 10, "seen": 10, "how": {"triangulated": 10}}
    lines = run.summary_lines(busy, pics, ["North", "South"], 5.0, 0.0)
    assert lines[0].startswith("2 detections/s, detector 30.0 ms") and lines[1].startswith("  colours: North")


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
    print("ok: detection in its own thread, and a notice while it waits too long")
