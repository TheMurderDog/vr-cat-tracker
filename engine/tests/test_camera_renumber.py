"""Cameras unplugged and plugged back in, in another order, each end up showing their own picture again. Windows
numbers the cameras in the order it lists them and can renumber the ones already open; seen Dec 2026: after all
four were unplugged and plugged back in, South showed West's picture. Run from engine/:
python tests/test_camera_renumber.py (no cameras needed: a pretend Windows camera list and pretend cameras)."""
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import cv2  # noqa: E402
import numpy as np  # noqa: E402

import capture.camera as camera  # noqa: E402
import capture.devices as devices  # noqa: E402

W, H = 320, 240
NAMES = ["North", "West", "South", "East"]
PATHS = {n: f"\\\\?\\usb#vid_32e4&pid_4689&mi_00#{n.lower()}#{{guid}}" for n in NAMES}
RANK = {"West": 0, "South": 1, "East": 2, "North": 3}  # the order Windows lists them in, whatever order they're plugged


class PretendWindows:
    """Which cameras are plugged in. Like DirectShow, a camera's id is its place in the list, and (the harmful case)
    an open camera reads from whatever device has its id now: what happened when Windows renumbered."""

    def __init__(self):
        self.lock = threading.Lock()
        self.plugged = set(NAMES)
        rng = np.random.default_rng(1)
        yy, xx = np.mgrid[0:H, 0:W]
        self.base = {}
        for k, n in enumerate(NAMES):  # a different picture per camera: gradients at different angles
            a = np.deg2rad(30 + 70 * k)
            g = (np.cos(a) * xx / W + np.sin(a) * yy / H)
            g = (g - g.min()) / (g.max() - g.min()) * 180 + 30
            self.base[n] = np.dstack([g, np.roll(g, 40 * k, axis=1), g[::-1]]).astype(np.uint8)
        self.rng = rng

    def listed(self):
        with self.lock:
            return sorted(self.plugged, key=RANK.get)

    def list_devices(self):
        return [("HD USB Camera", PATHS[n]) for n in self.listed()]

    def frame(self, index):
        names = self.listed()
        if index >= len(names):
            return None, None
        n = names[index]
        noise = self.rng.integers(-6, 7, size=(H, W, 3))  # sensor noise (also keeps the damaged-frame check quiet)
        return np.clip(self.base[n].astype(np.int16) + noise, 0, 255).astype(np.uint8), n


WIN = PretendWindows()
FOURCC = cv2.VideoWriter_fourcc(*"MJPG")


class PretendCapture:
    def __init__(self, index, backend=None):
        self.index = index
        self.open = index < len(WIN.listed())
        self.last = None

    def isOpened(self):
        return self.open

    def set(self, prop, value):
        return True

    def get(self, prop):
        return {cv2.CAP_PROP_FRAME_WIDTH: W, cv2.CAP_PROP_FRAME_HEIGHT: H, cv2.CAP_PROP_FPS: 60,
                cv2.CAP_PROP_FOURCC: FOURCC}.get(prop, 0.0)

    def getBackendName(self):
        return "PRETEND"

    def read(self):
        time.sleep(1 / 60)
        if not self.open:
            return False, None
        frame, who = WIN.frame(self.index)
        self.last = who
        return (frame is not None), frame

    def release(self):
        self.open = False


def settings():
    listed = sorted(NAMES, key=RANK.get)
    return {"cameras": {"backend": "dshow", "ids": [listed.index(n) for n in NAMES], "names": NAMES, "keys": NAMES,
                        "devices": [PATHS[n] for n in NAMES], "width": W, "height": H, "fps": 60, "fourcc": "MJPG",
                        "unplug_after_s": 0.3, "open_delay_s": 0.0, "find_wait_s": 0.0}}


def install():
    camera.cv2.VideoCapture = PretendCapture
    camera.hold_cameras = lambda log=None, **kw: True
    devices.list_devices = WIN.list_devices
    camera.RESCAN_EVERY_S = 0.05


def wait_for(cond, seconds, what):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if cond():
            return
        time.sleep(0.02)
    raise AssertionError(f"timed out waiting: {what}")


def showing(cam):
    """Whose picture the camera is passing on now (None while it has none, or only its unplugged picture)."""
    item = cam.latest(rotated=False)
    if item is None or item[2] == -1:
        return None
    diff = {n: float(np.abs(item[0].astype(np.int16) - b).mean()) for n, b in WIN.base.items()}
    return min(diff, key=diff.get)


def all_own(cams):
    return all(showing(c) == c.name for c in cams)


def replug_in_another_order():
    import logging
    log = logging.getLogger("test")
    cams, errors = camera.open_cameras(settings(), log)
    assert not errors and len(cams) == 4, errors
    for c in cams:
        c.start()
    try:
        wait_for(lambda: all_own(cams), 5, "every camera showing its own picture at the start")
        with WIN.lock:
            WIN.plugged.clear()
        wait_for(lambda: all(c.state == "unplugged" for c in cams), 5, "all four seen unplugged")
        # plugged back in one at a time, South first: Windows lists West before South, so South's id moves
        for n in ["South", "West", "East", "North"]:
            with WIN.lock:
                WIN.plugged.add(n)
            time.sleep(0.4)
        wait_for(lambda: all(c.state == "ok" for c in cams), 5, "all four back")
        wait_for(lambda: all_own(cams), 5, "every camera showing its own picture after replugging: "
                 + ", ".join(f"{c.name} shows {showing(c)}" for c in cams))
        time.sleep(0.5)  # and it stays that way
        assert all_own(cams), ", ".join(f"{c.name} shows {showing(c)}" for c in cams)
        ids = [c.device_id for c in cams]
        assert len(set(ids)) == 4, f"two cameras on one id: {ids}"
        assert ids == [WIN.listed().index(c.name) for c in cams], ids
    finally:
        for c in cams:
            c.stop()
    assert not camera._HELD, camera._HELD


def ids_not_shared():
    cfg = settings()["cameras"]
    a = camera.Camera(0, 1, cfg, "none", path=PATHS["North"])
    b = camera.Camera(1, 1, cfg, "none", path=PATHS["West"])
    a._claim()
    try:
        b._claim()
        raise AssertionError("a second camera took an id already open")
    except RuntimeError as e:
        assert "open as the North camera" in str(e), e
    a._unclaim()
    b._claim()
    b._unclaim()
    assert not camera._HELD


def renumbering_is_noticed():
    cfg = settings()["cameras"]
    with WIN.lock:
        WIN.plugged = {"South"}
    s = camera.Camera(2, 0, cfg, "none", path=PATHS["South"])
    s._claim()
    s.state = "ok"
    try:
        assert camera.check_ids(WIN.list_devices()) == [], "nothing changed yet"
        with WIN.lock:
            WIN.plugged.add("West")  # listed first: South is id 1 now
        assert camera.check_ids(WIN.list_devices()) == [s]
        assert "it was id 0, now 1" in s._reopen, s._reopen
        assert camera.check_ids(None) == [] and camera.check_ids([]) == [], "a list that can't be read changes nothing"
    finally:
        s._unclaim()
        with WIN.lock:
            WIN.plugged = set(NAMES)


def same_picture_reopens_both():
    cfg = settings()["cameras"]
    a = camera.Camera(1, 0, cfg, "none")
    b = camera.Camera(2, 1, cfg, "none")
    pic = cv2.cvtColor(cv2.resize(WIN.frame(0)[0], (32, 24), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
    other = cv2.cvtColor(cv2.resize(WIN.frame(1)[0], (32, 24), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
    plain = np.full_like(pic, 12)
    try:
        t = 100.0
        for k in range(40):  # different pictures: nothing happens
            assert not a._same_as_another(pic, t + k * 0.05) and not b._same_as_another(other, t + k * 0.05)
        assert a._reopen is None and b._reopen is None
        t = 200.0
        for k in range(40):  # plain (dark, or covered) pictures can match by chance: not counted
            assert not a._same_as_another(plain, t + k * 0.05) and not b._same_as_another(plain, t + k * 0.05)
        assert a._reopen is None and b._reopen is None
        t, hit = 300.0, None
        for k in range(40):  # the same picture for over a second: both are opened again
            if a._same_as_another(pic, t + k * 0.05) or b._same_as_another(pic, t + k * 0.05 + 0.01):
                hit = k * 0.05
                break
        assert hit is not None and hit >= camera.TWIN_S - 0.05, hit
        assert a._reopen and b._reopen, (a._reopen, b._reopen)
    finally:
        a._unclaim()
        b._unclaim()


def main():
    import logging
    logging.disable(logging.WARNING)  # the cameras' own unplugged / back lines: expected here
    install()
    ids_not_shared()
    renumbering_is_noticed()
    same_picture_reopens_both()
    replug_in_another_order()
    print("ok: after replugging in another order every camera shows its own picture, no id was shared, "
          "renumbering and two cameras with one picture are noticed")


if __name__ == "__main__":
    main()
