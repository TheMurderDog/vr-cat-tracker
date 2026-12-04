"""vrlink.head_notice_pose gives the same numbers as the poses written out by hand in run.py (and, with no tilt, in
watchdog.py), so moving those callers to it later changes nothing. Run from engine/: python tests/test_head_notice_pose.py"""
import sys
import types
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
try:
    import openvr  # noqa: F401
except ImportError:  # only the pose helper is used here
    sys.modules["openvr"] = types.SimpleNamespace(TrackingUniverseRawAndUncalibrated=0, TrackingUniverseStanding=1)
from cat_tracker.vrlink import head_notice_pose  # noqa: E402


def by_hand(y, z, tilt):  # as run.py writes it
    T = np.eye(4)
    T[:3, 3] = [0.0, y, z]
    T[:3, :3] = [[1, 0, 0], [0, np.cos(tilt), np.sin(tilt)], [0, -np.sin(tilt), np.cos(tilt)]]
    return T


def main():
    for y, z, tilt in [(-0.2, -1.2, 0.15), (-0.42, -1.2, 0.3), (-0.35, -1.2, 0.3)]:
        got = head_notice_pose(0.0, -y, -z, tilt)
        assert np.array_equal(got, by_hand(y, z, tilt)), (y, z, tilt, got)
    flat = np.eye(4)
    flat[:3, 3] = [0.1, -0.3, -1.0]
    assert np.array_equal(head_notice_pose(0.1, 0.3, 1.0), flat)  # no tilt, as watchdog.py places its notice
    print("ok: head_notice_pose matches the hand-written notice poses")


if __name__ == "__main__":
    main()
