"""The anchor check asks for a new walk-around only when it must.

Dec 2026: one setup got 13 re-anchor notices in two weeks with nothing moved. One check is 20 head sightings from
one spot and one posture, so it reads a few cm off by itself (2,940 checks there: median 22 mm, 1 in 4 over
30 mm). A notice after "3 shifts in a row" kept firing on that. Here a simulated room checks that:
nothing moved gives no notice; a bump or a turn of the cameras is fixed quietly; a big move still asks.
Simulated sightings only: no cameras, pose model or SteamVR needed. Run from engine/:
python tests/test_anchor_check.py (or with pytest)."""
import math
import sys
import tempfile
import types
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
try:
    from cat_tracker import anchor  # noqa: E402
except ImportError:  # no OpenCV / pose model here: the check itself doesn't need them
    for name in ("fusion", "fusion.align", "fusion.triangulate", "pose", "pose.baseline"):
        sys.modules[name] = types.ModuleType(name)
    sys.modules["fusion.triangulate"].triangulate = None
    sys.modules["fusion"].align = sys.modules["fusion.align"]
    sys.modules["pose"].baseline = sys.modules["pose.baseline"]
    sys.modules.pop("cat_tracker.anchor", None)
    from cat_tracker import anchor  # noqa: E402


class Log:
    def __init__(self):
        self.lines = []

    def info(self, msg, *a):
        self.lines.append(msg % a)

    warning = info


def turn(deg, t=(0.0, 0.0, 0.0)):
    c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    T = np.eye(4)
    T[:3, :3] = [[c, 0, s], [0, 1, 0], [-s, 0, c]]
    T[:3, 3] = t
    return T


def simulate(true_T, checks, seed, saved_T=None):
    """Feeds `checks` anchor checks of a person moving around a 2 x 2 m area, whose head the cameras see a few
    cm off in a way that changes slowly with posture (like the real logs). Returns (notices, still asking at
    the end, worst marker error in m anywhere in a 3 x 3 m room, floor to head height)."""
    rng = np.random.default_rng(seed)
    tmp = Path(tempfile.mkdtemp())
    cfg = {"cat": {"anchor": {"file": str(tmp / "anchor.json"), "min_spread_m": 0.8, "max_residual_m": 0.06},
                   "anchor_check": {}},
           "fusion": {"headset_to_head_m": [0.0, 0.0, 0.05]}}
    check = anchor.AnchorCheck(cfg, Log())
    T = np.eye(4) if saved_T is None else saved_T.copy()
    pos, bias = np.array([0.0, 1.4, 0.0]), rng.normal(0, 0.014, 3)
    notices, asking = 0, False
    for _ in range(checks):
        if rng.random() < 0.1:  # walks somewhere else now and then, otherwise shuffles about
            pos = np.array([rng.uniform(-1, 1), rng.uniform(1.1, 1.6), rng.uniform(-1, 1)])
        else:
            pos = pos + rng.normal(0, 0.08, 3) * [1, 0.2, 1]
        pos[[0, 2]] = np.clip(pos[[0, 2]], -1, 1)
        bias = 0.7 * bias + math.sqrt(1 - 0.49) * rng.normal(0, 0.014, 3)  # posture: a few cm, slowly changing
        raw = pos + rng.normal(0, 0.03, (20, 3)) * [1, 0.2, 1]
        cam = raw @ true_T[:3, :3].T + true_T[:3, 3] + bias + rng.normal(0, 0.005, (20, 3))
        T2 = check._judge(raw, cam, T, None)
        if T2 is not None:
            T = T2
        if check.needs_reanchor and not asking:
            notices += 1
        asking = check.needs_reanchor
    room = np.array([[x, h, z] for x in (-1.5, 0, 1.5) for z in (-1.5, 0, 1.5) for h in (0.2, 1.6)])
    worst = float(np.max(np.linalg.norm((room @ true_T[:3, :3].T + true_T[:3, 3]) - (room @ T[:3, :3].T + T[:3, 3]),
                                        axis=1)))
    return notices, asking, worst


def test_nothing_moved_no_notice():
    for seed in range(3):
        notices, asking, worst = simulate(np.eye(4), 1500, seed)  # ~3 days of play at the real check rate
        assert notices == 0, (seed, notices)
        assert worst < 0.06, (seed, worst)


def test_bumped_camera_fixed_quietly():
    for seed in range(3):
        notices, asking, worst = simulate(turn(0, (0.10, 0.0, 0.0)), 60, seed)
        assert notices == 0 and not asking, seed
        assert worst < 0.10, (seed, worst)


def test_turned_room_fixed_quietly():
    for deg in (3, 15):
        for seed in range(3):
            notices, asking, worst = simulate(turn(deg), 80, seed)
            assert notices == 0 and not asking, (deg, seed)
            assert worst < 0.10, (deg, seed, worst)


def test_big_move_still_asks():
    for seed in range(3):
        notices, asking, worst = simulate(turn(0, (0.40, 0.0, 0.0)), 3, seed)
        assert notices == 1 and asking, seed


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
