"""Is each camera the one its name says? Identical cameras are told apart only by the USB port they're in, so two
plugged back into each other's ports swap names, and each is then used with the other's calibration (seen Dec 2026:
North and South swapped after all four were unplugged, and the cat's marker jumped around, with no warning).

The room calibration saved one picture per camera (my_data/calibration/reference_<key>.png). A camera's picture
now is compared with every camera's reference picture, by matching small corner-like features (OpenCV's ORB) that
agree on one view change. A camera whose picture matches another camera's reference picture far better than its own
counts as swapped. When too little matches (dark room, or the view changed since the calibration) it can't tell, and
says so: it can notice a swap, not prove there's none.

Measured on the test setup's pictures (one per camera from 388 earlier sessions, 1,472 pictures, Dec 2026), at
full width (1280): no camera was called swapped; the most features a wrong reference matched was 15; the 87 pictures
from two real mix-ups (North and South in each other's ports, and North's camera filed as South with North left out)
matched the other camera's picture 25 to 161, and 86 of them counted as swapped. North's reference picture is a weak
one (median 74 matches with the right camera, 12 of 368 under 30), so North is sometimes "can't tell"; a swap with
North is then still caught from the other camera's side. At 640 wide, North's median was 19 and only 50 of the 87
were caught. camera.py then uses the two the right way round for that run (or, when that isn't clear, leaves both
out). One check took about 48 ms there (at most about 100 ms), on its own thread.
"""

import threading
from pathlib import Path

import cv2
import numpy as np

MIN_MATCHES = 30   # another camera's reference has to match at least this many features...
TIMES = 3.0        # ...and this many times more than its own, before a camera counts as swapped
SIDE = 1280        # pictures are compared at this width at most (640 missed most mix-ups with a weak reference)
FEATURES = 1500    # ORB features per picture
RATIO = 0.75       # a feature match counts only when clearly better than the next best (Lowe's ratio test)
RANSAC_PX = 5.0    # ...and only when it fits one consistent view change with the others (a homography, RANSAC)


def _features(img, orb):
    if img is None:
        return None
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
    h, w = gray.shape[:2]
    if w > SIDE:
        gray = cv2.resize(gray, (SIDE, int(round(h * SIDE / w))), interpolation=cv2.INTER_AREA)
    kp, des = orb.detectAndCompute(gray, None)
    if des is None:
        return None
    return np.float32([k.pt for k in kp]), des


def _count(a, b):
    """Features of a that match b and agree on one view change: chance matches between two different views rarely
    agree, so this separates the right reference from the others more clearly than a plain match count."""
    if a is None or b is None or len(a[1]) < 2 or len(b[1]) < 2:
        return 0
    pairs = cv2.BFMatcher(cv2.NORM_HAMMING).knnMatch(a[1], b[1], k=2)
    good = [p[0] for p in pairs if len(p) == 2 and p[0].distance < RATIO * p[1].distance]
    if len(good) < 8:
        return 0
    src = a[0][[m.queryIdx for m in good]]
    dst = b[0][[m.trainIdx for m in good]]
    _, inliers = cv2.findHomography(src, dst, cv2.RANSAC, RANSAC_PX)
    return 0 if inliers is None else int(inliers.sum())


class References:
    """Every camera's reference picture, by calibration key. images: {key: picture} (raw, as the camera sends it)."""

    def __init__(self, images):
        self._orb = cv2.ORB_create(FEATURES)
        self._lock = threading.Lock()
        self.des = {k: _features(img, self._orb) for k, img in images.items() if img is not None}
        self.cams = []  # the cameras checked against these (open_cameras): a swap marks both cameras in it

    @classmethod
    def load(cls, folder, keys):
        """From my_data/calibration: None when fewer than two cameras have a reference picture (nothing to compare)."""
        files = {k: Path(folder) / f"reference_{k}.png" for k in keys}
        images = {k: cv2.imread(str(f)) for k, f in files.items() if f.is_file()}
        images = {k: v for k, v in images.items() if v is not None}
        return cls(images) if len(images) >= 2 else None

    def scores(self, frame):
        """{key: matching features} of a raw picture against every reference picture."""
        with self._lock:  # one ORB object, used by every camera's check
            live = _features(frame, self._orb)
        return {k: _count(live, d) for k, d in self.des.items()}

    def verdict(self, frame, own_key):
        """("ok" | "swapped" | "unknown", best other key, matches with its own reference, matches with that one).
        frame: a raw picture from the camera filed under own_key. "ok": it matches its own reference (MIN_MATCHES or
        more) and no other clearly better; "unknown": too few matches to tell (dark, a weak reference picture, or the
        view changed), which can hide a swap."""
        if own_key not in self.des:
            return "unknown", None, 0, 0
        scores = self.scores(frame)
        own = scores.pop(own_key)
        if not scores:
            return "unknown", None, own, 0
        best = max(scores, key=scores.get)
        if scores[best] >= MIN_MATCHES and scores[best] >= TIMES * max(own, 1):
            return "swapped", best, own, scores[best]
        return ("ok" if own >= MIN_MATCHES else "unknown"), best, own, scores[best]
