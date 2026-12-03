"""SteamVR turning down one overlay call must not stop the tracker, and the call is tried again next update.

Nov 27: SteamVR answered OverlayError_RequestFailed to setOverlayFromFile while the cat's icon changed, and the
tracker stopped. vrlink now skips a turned-down call and tries again on the next update.
Fake SteamVR only: run from engine/ with python tests/test_overlay_refused.py (or pytest).
"""

import sys
import types
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
ovr = sys.modules.setdefault("openvr", types.ModuleType("openvr"))


class OverlayError(Exception):
    pass


if not hasattr(ovr, "error_code"):
    ovr.error_code = types.SimpleNamespace(OverlayError=OverlayError)
for k, v in {"TrackingUniverseRawAndUncalibrated": 2, "TrackingUniverseStanding": 1,
             "k_unTrackedDeviceIndex_Hmd": 0}.items():
    if not hasattr(ovr, k):
        setattr(ovr, k, v)
if not hasattr(ovr, "HmdMatrix34_t"):
    ovr.HmdMatrix34_t = lambda: types.SimpleNamespace(m=[[0.0] * 4 for _ in range(3)])

from cat_tracker import vrlink  # noqa: E402


class FlakyOverlay:
    """Turns down the next `fail` calls, then works."""

    def __init__(self):
        self.fail, self.calls = 0, []

    def _call(self, name, *a):
        if self.fail:
            self.fail -= 1
            raise vrlink.openvr.error_code.OverlayError("OverlayError_RequestFailed")
        self.calls.append((name,) + a)

    def __getattr__(self, name):
        return lambda *a: self._call(name, *a)


def link():
    v = vrlink.VRLink.__new__(vrlink.VRLink)  # no SteamVR: skip openvr.init
    v.ov = FlakyOverlay()
    v.overlays = {"icon": {"h": 1, "image": "cat.png", "shown": False}}
    v.refused = {"n": 0, "logged": -1e9}
    return v


def test_picture_refused_then_retried():
    v = link()
    v.ov.fail = 1
    assert v.set_image("icon", "cat_close.png") is False
    assert v.overlays["icon"]["image"] == "cat.png", "not marked as shown while SteamVR turned it down"
    assert v.set_image("icon", "cat_close.png") is True, "the next update tries again"
    assert v.overlays["icon"]["image"] == "cat_close.png"
    assert v.refused["n"] == 1


def test_place_refused_then_retried():
    v = link()
    v.ov.fail = 1
    v.place("icon", np.eye(4), 1.0)  # no exception
    assert v.overlays["icon"]["shown"] is False
    v.place("icon", np.eye(4), 1.0)
    assert v.overlays["icon"]["shown"] is True
    v.ov.fail = 1
    v.place_on_head("icon", None, 0)  # hiding turned down: still counted as shown, so it's hidden next time
    assert v.overlays["icon"]["shown"] is True
    v.place_on_head("icon", None, 0)
    assert v.overlays["icon"]["shown"] is False


def test_watchdog_notice_retried():
    from cat_tracker.watchdog import keep_notice
    v = link()
    v.overlays["watchdog"] = {"h": 2, "image": "stopped.png", "shown": False}
    T = np.eye(4)
    v.ov.fail = 2  # SteamVR turns down the first two calls (the new picture, then the placement)
    assert keep_notice(v, "frozen.png", T) is False
    assert keep_notice(v, "frozen.png", T) is True, "the next check shows it after all"
    assert v.overlays["watchdog"]["image"] == "frozen.png" and v.overlays["watchdog"]["shown"]
    v.ov.fail = 1
    assert keep_notice(v, None, T) is False, "a turned-down hide..."
    assert keep_notice(v, None, T) is True, "...is tried again"
    assert not v.overlays["watchdog"]["shown"]


def test_watchdog_exit_text():
    from cat_tracker.watchdog import describe_exit
    assert "access violation" in describe_exit(0xC0000005)
    assert "access violation" in describe_exit(-1073741819)  # the same code as a signed number
    assert describe_exit(None) == "exit code unknown"
    assert describe_exit(3) == "exit code 3"


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
    print("ok: a turned-down overlay call is skipped and tried again, not a stopped tracker")
