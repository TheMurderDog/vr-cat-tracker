"""The app's banner while the tracker's loop is stuck (review step 9, stability 6). The status is written by its
own thread, so it keeps arriving while the loop is stuck; the app goes by the loop's age (loop_s) against
health.hang_s, and allows the slow steps the heartbeat names, as the VR watchdog does. Also: the wait of a slow
detection in the detail line, and unplugged cameras in the camera list. Needs PySide6. Run from engine/:
python tests/test_app_frozen.py"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cat_app.backend import Backend  # noqa: E402


class Stub:
    """Only what the banner reads, without the app's window, files or link."""
    frozen_s = Backend.frozen_s

    def __init__(self, status, grace_until=0.0):
        self._status, self._connected, self._grace_until = status, True, grace_until
        self.starting = self.otherTracker = False

    def _heartbeat(self):
        return True


def show(st, **k):
    b = Stub(st, **k)
    return Backend.level.fget(b), Backend.headline.fget(b), Backend.detail.fget(b)


def main():
    seen = {"running": True, "vr": True, "anchor": {"have": True}, "hang_s": 3.0,
            "cat": {"state": "seen", "dist": 2.0, "kind": "normal"}}
    level, head, _ = show({**seen, "loop_s": 0})
    assert (level, head) == ("ok", "Cat seen, about 2.0 m from you"), (level, head)
    level, head, _ = show({**seen, "loop_s": 2})  # under hang_s: not yet
    assert level == "ok", level
    level, head, detail = show({**seen, "loop_s": 5})
    assert (level, head) == ("alert", "Tracker not responding"), (level, head)
    assert "5 s" in detail, detail
    level, head, _ = show({**seen, "loop_s": 5}, grace_until=time.time() + 20)  # loading the pose model, say
    assert level == "ok", "a slow step the heartbeat names isn't a freeze (the watchdog allows it too)"
    level, head, _ = show({**seen, "loop_s": None})  # before the loop's first round
    assert level == "ok", level
    level, head, _ = show({k: v for k, v in seen.items() if k != "hang_s"} | {"loop_s": 4})  # older tracker: 3 s
    assert head == "Tracker not responding", head

    wait = {**seen, "problem": ["detector_wait", "Cat tracker: position not updating",
                                ["The graphics card is too busy right now."]], "detect_wait_s": 7, "loop_s": 0}
    level, head, detail = show(wait)
    assert level == "alert" and head == "Position not updating", (level, head)
    assert detail.endswith("(no new position for 7 s)"), detail

    cams = Stub({"cameras": {"names": ["n", "e", "s"], "stale": [1, 2], "unplugged": [2]}})
    got = Backend.cameraList.fget(cams)
    assert [(c["ok"], c["unplugged"]) for c in got] == [(True, False), (False, False), (False, True)], got
    print("ok: the app says when the tracker's loop is stuck, how long a detection waits, and which cameras are out")


if __name__ == "__main__":
    main()
