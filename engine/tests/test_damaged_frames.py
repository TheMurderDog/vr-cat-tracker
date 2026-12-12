"""Torn pictures are dropped: when a camera's picture loses data on the way (a loose plug, a failing cable), the rest
of it comes out shifted sideways with a grey bottom (seen Dec 2026 on one camera; the blocky-bottom check missed
them). Good pictures, and a room with a sharp edge across the whole view, are kept. Run from engine/:
python tests/test_damaged_frames.py (no cameras needed: made-up pictures)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import cv2  # noqa: E402
import numpy as np  # noqa: E402

from capture.camera import TearCheck, damaged  # noqa: E402
from test_camera_identity import room  # noqa: E402

RNG = np.random.default_rng(7)


def view(seed):
    """A made-up camera view, softened like a real lens."""
    return cv2.GaussianBlur(room(seed), (0, 0), 2.5)


def shot(img):
    """One picture of it: a little sensor noise, then the camera's JPEG."""
    noisy = np.clip(img.astype(np.int16) + RNG.integers(-3, 4, img.shape), 0, 255).astype(np.uint8)
    return cv2.imdecode(cv2.imencode(".jpg", noisy, [cv2.IMWRITE_JPEG_QUALITY, 85])[1], cv2.IMREAD_COLOR)


def torn(img):
    """Data lost from row 304: the rest shifted sideways, and from row 480 left grey."""
    out = img.copy()
    out[304:] = np.roll(img[304:], 137, axis=1)
    out[480:] = 128
    return out


def run(check, img, n):
    return [damaged(shot(img), tear=check) for _ in range(n)]


def good_pictures_are_kept():
    for seed in (1, 2, 3):
        check = TearCheck()
        got = run(check, view(seed), 60)
        assert got == [None] * 60, f"room {seed}: good pictures dropped as {set(got) - {None}}"
    print("ok: good pictures are kept")


def torn_pictures_are_dropped():
    for seed in (1, 2, 3, 4):
        check = TearCheck()
        img = view(seed)
        assert run(check, img, 30) == [None] * 30
        assert damaged(shot(torn(img)), tear=check) == "torn", f"room {seed}: a torn picture was kept"
        assert run(check, img, 5) == [None] * 5, f"room {seed}: good pictures dropped after a torn one"
    print("ok: torn pictures are dropped")


def nothing_is_torn_at_first():
    check = TearCheck()
    img = view(5)
    got = [damaged(shot(torn(img)), tear=check) for _ in range(5)]
    assert got == [None] * 5, "the first pictures were judged before the camera's usual score was known"
    print("ok: nothing is judged torn in the first pictures")


def sharp_room_edge_is_kept():
    img = view(9)
    img[400:] = (img[400:] * 0.4).astype(np.uint8)  # a wall meeting a dark floor, level, across the whole view
    check = TearCheck()
    got = run(check, img, 80)
    assert got == [None] * 80, f"a room with a straight edge lost {sum(g is not None for g in got)} of 80 pictures"
    print("ok: a room with a straight edge across the view is kept")


def main():
    good_pictures_are_kept()
    torn_pictures_are_dropped()
    nothing_is_torn_at_first()
    sharp_room_edge_is_kept()


if __name__ == "__main__":
    main()
