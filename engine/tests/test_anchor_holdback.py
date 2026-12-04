"""Review step 10b: the anchor check waits while the graphics card can't keep up, and slow steps get log lines.
- AnchorCheck.hold: one log line, a running check starts over, the next step() runs it (and says so).
- SlowLog: a line for a step over 0.5 s, then at most one every 5 s per kind, with a count.
- vrlink: a SteamVR call over 0.5 s gets a line naming it.
run.py's side (held on a slow look, run on the next quick one) is in tests/test_run_transcript.py,
vr_anchor_check_held. Run from engine/: python tests/test_anchor_holdback.py"""
import logging
import sys
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
try:
    import openvr  # noqa: F401
except ImportError:  # vrlink needs only a few names here
    class _PretendOpenVR(types.ModuleType):
        def __getattr__(self, k):
            if k.startswith("__"):
                raise AttributeError(k)
            setattr(self, k, hash(k) % 10000)
            return getattr(self, k)
    sys.modules["openvr"] = _PretendOpenVR("openvr")
from cat_tracker import anchor, slowlog, vrlink  # noqa: E402


class Lines(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines = []

    def emit(self, r):
        self.lines.append(r.getMessage())


def logger(name):
    log = logging.getLogger(name)
    h = Lines()
    log.addHandler(h)
    log.setLevel(logging.INFO)
    log.propagate = False
    return log, h


def main():
    log, h = logger("holdback_test")
    cfg = {"cat": {"anchor_check": {"first_after_s": 0}, "anchor": {}}, "fusion": {}, "pose": {}}
    c = anchor.AnchorCheck(cfg, log)
    now = c.next_at + 1
    assert c.due(now)
    c.started, c.raw, c.cam = now - 5, [1, 2], [3, 4]  # a check running
    c.hold(now, "the graphics card is busy")
    c.hold(now + 0.1, "the graphics card is busy")
    held = [x for x in h.lines if "held back" in x]
    assert len(held) == 1 and "graphics card is busy" in held[0], h.lines
    assert c.started is None and c.raw == [] and c.cam == [], "a running check starts over"
    def no_model(n):
        raise RuntimeError("no pose model here")
    c._load = no_model
    c.step([None], None, None, "raw_to_cam", now + 1)
    assert c.held is None and any("keeps up again" in x for x in h.lines), h.lines
    c2 = anchor.AnchorCheck(cfg, log)
    c2.on = False
    assert not c2.due(now), "a check that's off is never due"

    s_log, s = logger("slowlog_test")
    sl = slowlog.SlowLog(s_log)
    assert not sl.took("thing", 0.4)
    assert sl.took("thing", 0.7) and len(s.lines) == 1 and "thing took 0.70 s" in s.lines[0], s.lines
    sl.took("thing", 0.8)
    sl.took("other", 0.9)
    assert len(s.lines) == 2, "a second slow one within 5 s is counted, not logged; another kind is"
    sl.last["thing"] = (sl.last["thing"][0] - 6, sl.last["thing"][1])  # 6 s later
    sl.took("thing", 0.6)
    assert "(1 more over 0.5 s since the last line)" in s.lines[-1], s.lines

    v_log, v = logger("vrlink_test")
    vrlink.SLOW = slowlog.SlowLog(v_log)
    clock = iter([0.0, 0.8, 1.0, 1.1])
    real = vrlink.time.perf_counter
    vrlink.time.perf_counter = lambda: next(clock)
    try:
        class Slow:
            @vrlink._timed
            def headset(self):
                return "pose"
        assert Slow().headset() == "pose"
        assert v.lines and "SteamVR call headset took 0.80 s" in v.lines[0], v.lines
        assert Slow().headset() == "pose" and len(v.lines) == 1, "0.1 s isn't slow"
    finally:
        vrlink.time.perf_counter = real
    print("ok: the anchor check waits for the graphics card, and slow steps are named in the log")


if __name__ == "__main__":
    main()
