"""Two identical cameras plugged into each other's USB ports are noticed: each camera's picture is compared with the
room calibration's reference pictures (capture.identity), and a camera that looks like another one isn't used
(seen Dec 2026: North and South swapped after replugging, and the marker jumped). Run from engine/:
python tests/test_camera_identity.py (no cameras needed: pretend rooms and a pretend camera)."""
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import cv2  # noqa: E402
import numpy as np  # noqa: E402

import capture.camera as camera  # noqa: E402
from capture.identity import References  # noqa: E402

W, H = 1280, 720
NAMES = ["North", "West", "South", "East"]


def room(seed):
    """A made-up view of a room: shapes and edges, different for every seed."""
    rng = np.random.default_rng(seed)
    img = cv2.GaussianBlur(rng.integers(40, 90, (H, W, 3)).astype(np.uint8), (0, 0), 6)
    for _ in range(160):
        colour = tuple(int(v) for v in rng.integers(0, 255, 3))
        x, y = int(rng.integers(0, W)), int(rng.integers(0, H))
        kind = rng.integers(0, 3)
        if kind == 0:
            cv2.rectangle(img, (x, y), (x + int(rng.integers(20, 160)), y + int(rng.integers(20, 120))), colour, -1)
        elif kind == 1:
            cv2.circle(img, (x, y), int(rng.integers(8, 60)), colour, -1)
        else:
            cv2.line(img, (x, y), (int(rng.integers(0, W)), int(rng.integers(0, H))), colour, int(rng.integers(2, 6)))
    return img


ROOMS = {n: room(k + 1) for k, n in enumerate(NAMES)}


def now_view(img, seed=0, light=1.0):
    """The same view later: other light, sensor noise, the camera nudged by a few pixels."""
    rng = np.random.default_rng(100 + seed)
    out = np.clip(img.astype(np.float32) * light + rng.normal(0, 4, img.shape), 0, 255).astype(np.uint8)
    return cv2.warpAffine(out, np.float32([[1, 0, 3], [0, 1, -2]]), (W, H), borderMode=cv2.BORDER_REFLECT)


def verdicts():
    refs = References(ROOMS)
    for k, n in enumerate(NAMES):
        v, best, own, other = refs.verdict(now_view(ROOMS[n], k, 0.8), n)
        assert v == "ok", (n, v, best, own, other)
        assert own >= 3 * max(other, 1), (n, own, other)
    v, best, own, other = refs.verdict(now_view(ROOMS["South"], 7), "North")  # North's port has the South camera
    assert (v, best) == ("swapped", "South"), (v, best, own, other)
    weak = References({**ROOMS, "North": (cv2.GaussianBlur(ROOMS["North"], (0, 0), 9) * 0.3 + 60).astype(np.uint8)})
    v, best, own, other = weak.verdict(now_view(ROOMS["North"], 3), "South")  # South's port has the North camera
    assert v == "unknown", ("too few matches either way: it can't tell", v, best, own, other)
    dark = np.full((H, W, 3), 6, np.uint8)  # a dark room matches nothing: it can't tell, and flags nothing
    assert refs.verdict(dark, "North")[0] == "unknown"
    assert refs.verdict(ROOMS["North"], "Garage")[0] == "unknown", "a camera without a reference picture"
    assert References.load(tempfile.mkdtemp(), NAMES) is None, "no room calibration yet: no check"


class PretendCapture:
    """Sends whatever picture SHOWN holds: what the camera in this USB port really sees."""
    SHOWN = {}

    def __init__(self, index, backend=None):
        self.index, self.n = index, 0

    def isOpened(self):
        return True

    def set(self, prop, value):
        return True

    def get(self, prop):
        return {cv2.CAP_PROP_FRAME_WIDTH: W, cv2.CAP_PROP_FRAME_HEIGHT: H, cv2.CAP_PROP_FPS: 30,
                cv2.CAP_PROP_FOURCC: cv2.VideoWriter_fourcc(*"MJPG")}.get(prop, 0.0)

    def getBackendName(self):
        return "PRETEND"

    def read(self):
        time.sleep(1 / 30)
        self.n += 1
        return True, now_view(self.SHOWN[self.index], self.n % 5)

    def release(self):
        pass


def swapped_camera_is_not_used():
    camera.cv2.VideoCapture = PretendCapture
    camera.hold_cameras = lambda log=None, **kw: True
    camera.ID_SETTLE_S, camera.ID_RECHECK_S = 0.2, 0.3
    folder = Path(tempfile.mkdtemp())
    for n, img in ROOMS.items():
        cv2.imwrite(str(folder / f"reference_{n}.png"), img)
    # North's reference picture is a poor one (seen on the test PC: few features match even with the right camera),
    # so the camera filed as South (really North's) can't be caught by its own check: marking both catches it
    weak = cv2.GaussianBlur(ROOMS["North"], (0, 0), 9)
    cv2.imwrite(str(folder / "reference_North.png"), (weak * 0.3 + 60).astype(np.uint8))
    cfg = {"cameras": {"backend": "any", "ids": [0, 1, 2, 3], "names": NAMES, "width": W, "height": H, "fps": 30,
                       "fourcc": "MJPG", "open_delay_s": 0.0},
           "calibration": {"dir": str(folder)}}
    # North's and South's cameras in each other's ports
    PretendCapture.SHOWN = {0: ROOMS["South"], 1: ROOMS["West"], 2: ROOMS["North"], 3: ROOMS["East"]}
    import logging
    cams, errors = camera.open_cameras(cfg, logging.getLogger("test"))
    assert not errors
    for c in cams:
        c.start()
    try:
        by = {c.name: c for c in cams}
        end = time.monotonic() + 10
        while time.monotonic() < end and not (by["North"].state == by["South"].state == "swapped"):
            time.sleep(0.05)
        assert by["North"].state == "swapped" and by["North"].looks_like == "South", (by["North"].state,
                                                                                      by["North"].looks_like)
        assert by["South"].state == "swapped" and by["South"].looks_like == "North"  # marked along with North
        time.sleep(0.6)  # West and East were checked too, and look like themselves
        assert by["West"].state == "ok" and by["East"].state == "ok", (by["West"].state, by["East"].state)
        item = by["North"].latest()
        assert item[2] == -1, "a swapped camera's real picture isn't passed on"
        said = camera.say_camera_events(cams, None)
        assert any("looks like the South camera" in t for t in said), said
        # the cables swapped back: both look like themselves again at the next check
        PretendCapture.SHOWN = {0: ROOMS["North"], 1: ROOMS["West"], 2: ROOMS["South"], 3: ROOMS["East"]}
        end = time.monotonic() + 10
        while time.monotonic() < end and not all(c.state == "ok" for c in cams):
            time.sleep(0.05)
        assert all(c.state == "ok" for c in cams), [(c.name, c.state) for c in cams]
        assert by["North"].latest()[2] != -1
    finally:
        for c in cams:
            c.stop()
    # the room calibration makes the reference pictures: no check there
    cams, _ = camera.open_cameras(cfg, logging.getLogger("test"), identity=False)
    assert all(c.identity is None for c in cams)
    for c in cams:
        c.stop()


PORTS = {n: f"\\\\?\\usb#vid_32e4&pid_4689&mi_00#port-{n.lower()}#{{guid}}" for n in NAMES}  # saved per name


def who(cam):
    """Whose room the camera is passing on now (None while it passes on no real picture)."""
    item = cam.latest(rotated=False)
    if item is None or item[2] == -1:
        return None
    diff = {n: float(np.abs(cv2.resize(item[0], (160, 90)).astype(np.int16)
                            - cv2.resize(r, (160, 90)).astype(np.int16)).mean()) for n, r in ROOMS.items()}
    return min(diff, key=diff.get)


def swap_is_fixed():
    """DirectShow, ports saved per camera: North's and South's cameras in each other's ports are used the right way
    round, without touching the settings file; with North's weak reference picture, as on the test PC."""
    import capture.devices as devices
    import logging
    order = [PORTS[n] for n in NAMES]  # Windows lists the ports in this order: id = place in the list
    devices.list_devices = lambda: [("HD USB Camera", pth) for pth in order]
    # what is really plugged into each port: North's camera in South's port and South's in North's
    PretendCapture.SHOWN = {0: ROOMS["South"], 1: ROOMS["West"], 2: ROOMS["North"], 3: ROOMS["East"]}
    camera._FIXED.clear()
    folder = Path(tempfile.mkdtemp())
    for n, img in ROOMS.items():
        cv2.imwrite(str(folder / f"reference_{n}.png"), img)
    weak = cv2.GaussianBlur(ROOMS["North"], (0, 0), 9)
    cv2.imwrite(str(folder / "reference_North.png"), (weak * 0.3 + 60).astype(np.uint8))
    saved = [PORTS[n] for n in NAMES]
    cfg = {"cameras": {"backend": "dshow", "ids": [0, 1, 2, 3], "names": NAMES, "width": W, "height": H, "fps": 30,
                       "fourcc": "MJPG", "open_delay_s": 0.0, "find_wait_s": 0.0, "devices": list(saved)},
           "calibration": {"dir": str(folder)}}
    cams, errors = camera.open_cameras(cfg, logging.getLogger("test"))
    assert not errors
    for c in cams:
        c.start()
    try:
        by = {c.name: c for c in cams}
        end = time.monotonic() + 15
        while time.monotonic() < end and not all(who(c) == c.name for c in cams):
            time.sleep(0.05)
        assert all(who(c) == c.name for c in cams), [(c.name, c.state, who(c)) for c in cams]
        time.sleep(3 * camera.ID_SETTLE_S + 0.5)  # rechecked after the swap: still right, and not swapped back
        assert all(who(c) == c.name and c.state == "ok" for c in cams), [(c.name, c.state, who(c)) for c in cams]
        said = camera.say_camera_events(cams, None)
        assert any("North camera's USB port" in t or "South camera's USB port" in t for t in said), said
        assert by["North"].device_id == 2 and by["South"].device_id == 0, (by["North"].device_id,
                                                                           by["South"].device_id)
        assert cfg["cameras"]["devices"][0] == PORTS["South"], "swapped in memory, for reconnects this run"
        assert saved == [PORTS[n] for n in NAMES], "the saved list itself isn't changed"
    finally:
        for c in cams:
            c.stop()


def one_camera_in_a_wrong_place_is_left_out():
    """North's camera shows West's view while West looks like itself: nothing to swap; only North is left out."""
    import capture.devices as devices
    import logging
    order = [PORTS[n] for n in NAMES]
    devices.list_devices = lambda: [("HD USB Camera", pth) for pth in order]
    # from a little to the side and turned (two cameras sending the very same picture count as one camera opened
    # twice, a different check: see test_camera_renumber)
    turn = cv2.getRotationMatrix2D((W / 2, H / 2), 3, 1.05)
    turn[0, 2] += 30
    nearly_west = cv2.warpAffine(ROOMS["West"], turn, (W, H), borderMode=cv2.BORDER_REFLECT)
    PretendCapture.SHOWN = {0: nearly_west, 1: ROOMS["West"], 2: ROOMS["South"], 3: ROOMS["East"]}
    camera._FIXED.clear()
    folder = Path(tempfile.mkdtemp())
    for n, img in ROOMS.items():
        cv2.imwrite(str(folder / f"reference_{n}.png"), img)
    cfg = {"cameras": {"backend": "dshow", "ids": [0, 1, 2, 3], "names": NAMES, "width": W, "height": H, "fps": 30,
                       "fourcc": "MJPG", "open_delay_s": 0.0, "find_wait_s": 0.0,
                       "devices": [PORTS[n] for n in NAMES]},
           "calibration": {"dir": str(folder)}}
    cams, _ = camera.open_cameras(cfg, logging.getLogger("test"))
    for c in cams:
        c.start()
    try:
        by = {c.name: c for c in cams}
        end = time.monotonic() + 10
        while time.monotonic() < end and by["North"].state != "swapped":
            time.sleep(0.05)
        time.sleep(0.5)
        assert by["North"].state == "swapped" and by["North"].looks_like == "West", (by["North"].state,)
        assert by["West"].state == "ok" and who(by["West"]) == "West", "West looks like itself: still used"
        assert by["North"].device_id == 0, "nothing was swapped"
    finally:
        for c in cams:
            c.stop()


def camera_left_out_is_noticed():
    """Three cameras in the settings, North left out (seen Dec 2026): North's camera is in South's USB port. Its
    picture is compared with North's calibration picture too, so it isn't used as South."""
    import json
    import logging
    camera.cv2.VideoCapture = PretendCapture
    folder = Path(tempfile.mkdtemp())
    for n, img in ROOMS.items():
        cv2.imwrite(str(folder / f"reference_{n}.png"), img)
    (folder / "room.json").write_text(json.dumps({"cameras": [{"key": n} for n in NAMES]}), encoding="utf-8")
    three = ["West", "South", "East"]
    cfg = {"cameras": {"backend": "any", "ids": [0, 1, 2], "names": three, "width": W, "height": H, "fps": 30,
                       "fourcc": "MJPG", "open_delay_s": 0.0},
           "calibration": {"dir": str(folder)}}
    PretendCapture.SHOWN = {0: ROOMS["West"], 1: ROOMS["North"], 2: ROOMS["East"]}
    camera._FIXED.clear()
    cams, errors = camera.open_cameras(cfg, logging.getLogger("test"))
    assert not errors
    for c in cams:
        c.start()
    try:
        by = {c.name: c for c in cams}
        end = time.monotonic() + 10
        while time.monotonic() < end and by["South"].state != "swapped":
            time.sleep(0.05)
        time.sleep(0.5)
        assert by["South"].state == "swapped" and by["South"].looks_like == "North", (by["South"].state,
                                                                                      by["South"].looks_like)
        assert by["South"].latest()[2] == -1, "its picture isn't used as South's"
        assert by["West"].state == "ok" and by["East"].state == "ok", (by["West"].state, by["East"].state)
    finally:
        for c in cams:
            c.stop()


def main():
    import logging
    logging.disable(logging.WARNING)  # the cameras' own "looks like" lines: expected here
    verdicts()
    swapped_camera_is_not_used()
    swap_is_fixed()
    one_camera_in_a_wrong_place_is_left_out()
    camera_left_out_is_noticed()
    print("ok: two cameras in each other's USB ports are used the right way round; a camera that can't be placed "
          "isn't used; cameras that look like themselves are left alone")


if __name__ == "__main__":
    main()
