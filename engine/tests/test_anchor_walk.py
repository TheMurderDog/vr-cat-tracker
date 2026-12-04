"""The anchor walk goes one step per tracker update (so the cat tracking carries on meanwhile): it waits for the
headset to be on and moving, collects head sightings, saves a good fit, and gives up after anchor.wait_s when the
headset doesn't go on. Before, the walk held up the whole tracker, once for 150 s while it waited for the
headset, with no cat marker the whole time. Simulated headset and pose model: no cameras, GPU or SteamVR needed.
Run from engine/: python tests/test_anchor_walk.py (or with pytest)."""
import math
import sys
import tempfile
import types
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
try:
    from cat_tracker import anchor  # noqa: E402
except ImportError:  # no OpenCV / pose model here: the walk itself is stubbed below anyway
    for name in ("fusion", "fusion.align", "fusion.triangulate", "pose", "pose.baseline"):
        sys.modules[name] = types.ModuleType(name)
    sys.modules["fusion.triangulate"].triangulate = None
    sys.modules["fusion"].align = sys.modules["fusion.align"]
    sys.modules["pose"].baseline = sys.modules["pose.baseline"]
    sys.modules.pop("cat_tracker.anchor", None)
    from cat_tracker import anchor  # noqa: E402

TRUE_T = np.eye(4)  # raw -> camera, as the cameras would see it
TRUE_T[:3, 3] = [0.3, 0.0, -0.2]


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


class FakeVR:
    def __init__(self, clock):
        self.clock, self.on_head, self.walking = clock, True, True

    def headset(self):
        t = self.clock.t
        r = 0.9 if self.walking else 0.0
        M = np.eye(4)
        M[:3, 3] = [r * math.cos(0.5 * t), 1.6, r * math.sin(0.5 * t)]
        return M

    def worn(self):
        return self.on_head

    def universe_id(self):
        return 7


class FakePose:
    """Stands in for the camera core's pose model: 'sees' the head where the simulated headset is."""
    def __init__(self, vr):
        self.vr = vr

    def install(self):
        vr = self

        class PoseModels:
            def __init__(self, *a, **k):
                pass

            def pose_batch(self, pics, boxes):
                return [(np.zeros((17, 2)), np.ones(17)) for _ in pics]

        class CameraPose:
            def __init__(self, *a, **k):
                self.bbox = None

            def needs_detect(self):
                return True

            def detect(self, pic):
                self.bbox = (0, 0, 10, 10)
                return True

            def update(self, shape, kp, sc):
                return kp, sc

        def triangulate(rig, views, *a):
            hmd = vr.vr.headset()
            head = hmd[:3, 3] + hmd[:3, :3] @ np.array([0.0, 0.0, 0.05])
            return head @ TRUE_T[:3, :3].T + TRUE_T[:3, 3], None, None, None

        anchor.baseline = types.SimpleNamespace(PoseModels=PoseModels, CameraPose=CameraPose)
        anchor.triangulate = triangulate
        anchor.align = types.SimpleNamespace(head_point=lambda J: J)


class Log:
    def info(self, *a):
        pass

    warning = info


def setup():
    clock = Clock()
    vr = FakeVR(clock)
    FakePose(vr).install()
    tmp = Path(tempfile.mkdtemp())
    cfg = {"cat": {"anchor": {"file": str(tmp / "anchor.json"), "samples": 60, "timeout_s": 90, "wait_s": 120,
                              "min_spread_m": 0.8, "max_residual_m": 0.06}},
           "fusion": {"headset_to_head_m": [0.0, 0.0, 0.05]}, "pose": {}}
    anchor.backup = lambda cfg: None  # (no my_data/backups here)
    return clock, vr, cfg, tmp


def run_walk(walk, clock, vr, seconds, dt=1 / 30):
    n = 0
    for _ in range(int(seconds / dt)):
        clock.t += dt
        n += 1
        items = [(np.zeros((4, 4, 3)), clock.t, n) for _ in range(4)]
        out = walk.step(items, None, vr)
        if out is not None:
            return out, n
    return None, n


def test_walk_saves_a_good_anchor_step_by_step():
    clock, vr, cfg, tmp = setup()
    walk = anchor.Walk(cfg, Log(), now=clock)
    out, steps = run_walk(walk, clock, vr, 60)
    assert out is not None, "the walk didn't finish"
    T, why = out
    assert why is None, why
    assert np.allclose(T, TRUE_T, atol=0.01)
    assert (tmp / "anchor.json").is_file()
    assert steps > 60  # it took many short steps, each one handing control back to the tracker


def test_waits_for_the_headset_then_gives_up():
    clock, vr, cfg, tmp = setup()
    vr.on_head = False
    walk = anchor.Walk(cfg, Log(), now=clock)
    out, _ = run_walk(walk, clock, vr, 119)
    assert out is None and walk.phase == "wait"
    out, _ = run_walk(walk, clock, vr, 3)
    assert out is not None and out[0] is None and "headset" in out[1]
    assert not (tmp / "anchor.json").exists()


def test_stop_keeps_nothing():
    clock, vr, cfg, tmp = setup()
    walk = anchor.Walk(cfg, Log(), now=clock)
    run_walk(walk, clock, vr, 1)
    T, why = walk.stop()
    assert T is None and why.startswith("stopped")
    assert not (tmp / "anchor.json").exists()


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
