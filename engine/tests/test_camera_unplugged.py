"""An unplugged or missing camera: the notice stays up while it's out (it used to show once and clear, because the
camera reader's stand-in picture carries a fresh time stamp), its stand-in picture isn't run through the model, and
the stand-in is drawn once, not on every call.
Run from engine/: python tests/test_camera_unplugged.py (no cameras, SteamVR or graphics card needed)."""
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cat_tracker.health import Health  # noqa: E402

NAMES = ["north", "east", "south", "west"]


def real(age_s=0.0):
    return np.zeros((8, 8, 3), np.uint8), time.perf_counter_ns() - int(age_s * 1e9), 7


def stand_in():
    return np.zeros((8, 8, 3), np.uint8), time.perf_counter_ns(), -1


def test_health():
    h = Health({"camera_stale_s": 2.0}, NAMES)
    now = time.monotonic()
    # one unplugged: not sending from the first look, and the notice stays while it is out
    for k in range(5):
        assert h.cameras([real(), real(), stand_in(), real()], now + k) == [2]
        m = h.message(now + k)
        assert m is not None and m[1] == "Cat tracker: camera unplugged", m
        assert m[2] == ["Unplugged: south", "Tracking with the other cameras only."], m
    # back: the notice clears
    assert h.cameras([real()] * 4, now + 6) == [] and h.message(now + 6) is None
    # every camera unplugged (or never found at start: the same stand-in picture)
    assert h.cameras([stand_in()] * 4, now) == [0, 1, 2, 3]
    m = h.message(now)
    assert m[0] == "no_camera" and "NOT being tracked" in m[2][1], m
    # three out, one left: still placed, from one camera
    h.cameras([stand_in(), real(), stand_in(), stand_in()], now)
    m = h.message(now)
    assert m[2][-1] == "Only one camera left: the position is rougher.", m
    # one unplugged and one that stopped sending: both named, a "stopped" title
    h.cameras([stand_in(), real(5.0), real(), real()], now)
    m = h.message(now)
    assert m[1] == "Cat tracker: camera stopped" and m[2][:2] == ["Unplugged: north", "Not sending pictures: east"], m
    # a stopped camera alone: worded and keyed as before
    h.cameras([real(), real(5.0), real(), real()], now)
    assert h.message(now) == ("cameras:east", "Cat tracker: camera stopped",
                              ["Not sending pictures: east", "Tracking with the other cameras only."])


def test_detection_skips_stand_in():
    from cat_tracker.detect_loop import DetectLoop
    seen = []

    def det(frames):
        seen.append(len(frames))
        return [np.array([[1.0, 1.0, 5.0, 5.0, 0.9]]) for _ in frames]
    loop = DetectLoop(det)
    try:
        loop.submit([real(), stand_in(), real(), real()])
        res = loop.take(timeout=5.0)
        assert res is not None and res[3] is None, res
        assert seen == [3], "the stand-in picture isn't sent to the model"
        assert [len(b) for b in res[2]] == [1, 0, 1, 1], "no boxes for the unplugged camera, in its place"
        loop.submit([stand_in()] * 4)
        res = loop.take(timeout=5.0)
        assert seen == [3] and [len(b) for b in res[2]] == [0, 0, 0, 0], "all unplugged: the model isn't run"
    finally:
        loop.close()


def test_stand_in_drawn_once():
    from capture import camera
    cam = camera.Camera.__new__(camera.Camera)  # only the parts latest() uses while unplugged
    cam.state, cam.rotation, cam.name, cam.cfg, cam._stand_in = "unplugged", None, "south", {"width": 64, "height": 48}, {}
    drawn = []
    real_draw = camera.unplugged_frame

    def counting(*a, **k):
        drawn.append(a)
        return real_draw(*a, **k)
    camera.unplugged_frame = counting
    try:
        a, b = cam.latest(rotated=False), cam.latest(rotated=False)
        assert len(drawn) == 1 and a[2] == b[2] == -1 and a[0].shape == (48, 64, 3)
        a[0][:] = 0  # a caller drawing on its copy doesn't change the next one
        assert cam.latest(rotated=False)[0].any()
        cam.state = "missing"
        cam.latest(rotated=False)
        assert len(drawn) == 2 and drawn[-1] == (64, 48, "south"), drawn
    finally:
        camera.unplugged_frame = real_draw


def main():
    test_health()
    test_detection_skips_stand_in()
    test_stand_in_drawn_once()
    print("ok: an unplugged camera keeps its notice, is left out of detection, and its picture is drawn once")


if __name__ == "__main__":
    main()
