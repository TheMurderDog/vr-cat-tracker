"""Recorded pretend runs of the whole tracker loop (cat_tracker.run.main), compared with saved transcripts.

The referee for the clean-up: a change that should keep behaviour the same must leave these transcripts untouched,
and a change that alters what the tracker tells SteamVR updates them on purpose (and its pull request shows the
difference). Log text is not part of the transcripts.

The real run.main runs for a scripted stretch of pretend time. Only its edges are stand-ins:
- the clock (time.monotonic, perf_counter, time, sleep): pretend time, so nothing depends on how fast the PC is;
- cameras (open_cameras): four synthetic pictures a frame, with a block where the cat is;
- the detector and its thread (detect_loop.DetectLoop): boxes from projecting the scripted cat into each camera,
  ready after a scripted time (a usual look, one that fails, one that takes seconds, one that never returns);
- SteamVR (vrlink.VRLink): records every overlay call, with a scripted headset;
- the window and keys (cv2.imshow / waitKey), the voice, the watchdog process, the GPU readings and the pose model;
- my_data: a fresh temporary folder (settings/ is read from the repository, as shipped).

What is recorded: each VR call when it differs from the last call of the same kind for the same overlay (positions
in mm), the words of each VR notice drawn, what the voice says, keys the window handled, window pictures shown, files written in my_data (names with
the digits blanked), and main()'s return value. Each line starts with the pretend time since start. Every number is a whole number (ms, mm, thousandths of a
rotation matrix, percent), compared to within 2 so that small floating point differences between PCs don't count.

Run from engine/:
  python tests/test_run_transcript.py            compare with tests/data/run_transcript/*.txt
  python tests/test_run_transcript.py --update   write them again (only when a change in behaviour is meant)
  python tests/test_run_transcript.py NAME       one scenario"""
import argparse
import difflib
import faulthandler
import io
import itertools
import json
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
from contextlib import redirect_stdout
from pathlib import Path

import cv2
import numpy as np
import yaml

ENGINE = Path(__file__).resolve().parents[1]
REPO = ENGINE.parent
DATA = Path(__file__).resolve().parent / "data" / "run_transcript"
sys.path.insert(0, str(ENGINE))


class _PretendOpenVR(types.ModuleType):
    _n = itertools.count(1000)

    def __getattr__(self, k):
        if k.startswith("__"):
            raise AttributeError(k)
        v = next(self._n)
        setattr(self, k, v)
        return v


if "openvr" not in sys.modules:
    _ovr = _PretendOpenVR("openvr")
    _ovr.error_code = types.SimpleNamespace(OverlayError=type("OverlayError", (Exception,), {}))
    sys.modules["openvr"] = _ovr

W, H = 640, 480
NAMES = ["north", "east", "south", "west"]
START = 1000.0          # pretend monotonic clock at the start
EPOCH = 1_800_000_000.0  # pretend wall clock at the start


# ---------------------------------------------------------------- the pretend world
class Clock:
    def __init__(self):
        self.t = START
        self.events = []      # (at, fn) run once when the clock passes them
        self.on_advance = []  # fn() after each step of the clock
        self.main = threading.main_thread()

    def now(self):
        return self.t

    def advance(self, dt):
        if dt <= 0:
            return
        self.t += dt
        due = [e for e in self.events if e[0] <= self.t]
        for e in due:
            self.events.remove(e)
            e[1]()
        for fn in self.on_advance:
            fn()

    def sleep(self, s):
        if threading.current_thread() is self.main:
            self.advance(float(s))
        else:  # another thread (a picture saver): don't move the shared clock
            REAL_SLEEP(min(float(s), 0.005))

    def at(self, t, fn):
        self.events.append((START + t, fn))


REAL_SLEEP = time.sleep


def look_at(C, target):
    """rvec, tvec of an OpenCV camera at C looking at target (y up in the room, image y down)."""
    C, target = np.asarray(C, float), np.asarray(target, float)
    f = (target - C) / np.linalg.norm(target - C)
    r = np.cross(f, [0.0, 1.0, 0.0])
    r /= np.linalg.norm(r)
    d = np.cross(f, r)
    R = np.array([r, d, f])
    rvec, _ = cv2.Rodrigues(R)
    return rvec.ravel().tolist(), (-R @ C).tolist()


CAM_POS = [(0.0, 2.2, -2.5), (2.5, 2.2, 0.0), (0.0, 2.2, 2.5), (-2.5, 2.2, 0.0)]
K = np.array([[420.0, 0, W / 2], [0, 420.0, H / 2], [0, 0, 1]])


def write_calibration(cal_dir):
    cal_dir.mkdir(parents=True, exist_ok=True)
    cams = []
    for name, C in zip(NAMES, CAM_POS):
        rvec, tvec = look_at(C, (0.0, 0.0, 0.0))
        cams.append({"name": name, "key": name, "rvec": rvec, "tvec": tvec})
        (cal_dir / f"intrinsics_{name}.json").write_text(json.dumps({
            "camera": name, "image_size": [W, H], "model": "pinhole", "K": K.tolist(), "D": [0.0] * 5,
            "rms_px": 0.3, "status": "GOOD"}), encoding="utf-8")
    (cal_dir / "room.json").write_text(json.dumps({"cameras": cams}), encoding="utf-8")
    return cams


def project(cam, X):
    R, _ = cv2.Rodrigues(np.array(cam["rvec"], float))
    pc = R @ np.asarray(X, float) + np.array(cam["tvec"], float)
    if pc[2] <= 0.1:
        return None
    return (K @ (pc / pc[2]))[:2]


# camera space -> SteamVR raw space: turned 30 degrees about up and moved, so the anchor maths is exercised
_a = np.radians(30.0)
RAW_TO_CAM = np.array([[np.cos(_a), 0, np.sin(_a), 0.4], [0, 1, 0, -0.05], [-np.sin(_a), 0, np.cos(_a), -0.3],
                       [0, 0, 0, 1]])
CAM_TO_RAW = np.linalg.inv(RAW_TO_CAM)
RAW_TO_STANDING = np.array([[1, 0, 0, 0.1], [0, 1, 0, 0.0], [0, 0, 1, -0.2], [0, 0, 0, 1.0]])
HEAD_CAM = np.array([0.8, 1.6, 0.8])  # where you stand (camera space)


def cat_path(t):
    """The scripted cat (camera space), or None while it's out of view."""
    if t < 3.0 or t >= 34.0:
        return None
    a = np.array([-1.5, 0.15, -1.2])
    b = np.array([0.5, 0.15, 0.6])       # close to you (about 0.4 m)
    c = np.array([-0.5, 0.15, 1.2])
    if t < 9.0:
        return a + (b - a) * (t - 3.0) / 6.0
    if t < 15.0:
        return b                          # sits next to you
    if t < 21.0:
        return b + (c - b) * (t - 15.0) / 6.0
    return c                              # stays there, then leaves at 34 s


class World:
    """What a scenario changes: when a camera stops sending, is unplugged, how long each look takes."""

    def __init__(self, cams_cal, clock, stale=None, unplugged=None, slow=None, fail=None, hang_from=None,
                 first_slow=None, headset_off=False, save_fails_from=None, freeze=None):
        self.cal, self.clock = cams_cal, clock
        self.headset_off = headset_off    # the headset isn't on anyone's head (an anchor walk waits for it)
        self.save_fails_from = save_fails_from  # from then on, a label file in my_data/captures can't be written
        self.freeze = freeze              # (from, seconds): the tracker's loop is held up that long (a SteamVR call
        #                                   that doesn't return while the graphics card is stuck), in VR runs
        self.stale = stale or {}          # camera -> (from, to) s: no new pictures
        self.unplugged = unplugged or {}  # camera -> (from, to) s: the camera reader says "unplugged"
        self.slow = slow or []            # [(from, to, seconds a look takes)]
        self.fail = fail or []            # [(from, to)]: looks that raise
        self.hang_from = hang_from        # looks from then on never finish
        self.first_slow = first_slow      # the first look takes this long

    def t(self):
        return self.clock.now() - START


class FakeCamera:
    def __init__(self, i, world):
        self.i, self.world, self.name = i, world, NAMES[i]
        self.rotation = None
        self.state = "ok"
        self.frames = {}
        self.cfg = {"width": W, "height": H}

    def start(self):
        pass

    def stop(self):
        pass

    def queue_set(self, prop, value=None):
        pass

    def _state_at(self, t):
        a = self.world.unplugged.get(self.i)
        return "unplugged" if a and a[0] <= t < a[1] else "ok"

    def latest(self, rotated=True):
        t = self.world.t()
        self.state = self._state_at(t)
        if self.state == "unplugged":
            from capture.camera import unplugged_frame
            return unplugged_frame(W, H, self.name), time.perf_counter_ns(), -1
        s = self.world.stale.get(self.i)
        if s and s[0] <= t:
            t = min(t, s[0]) if t < s[1] else t
        seq = int(t * 30)
        if seq not in self.frames:
            self.frames = {seq: self._frame(seq / 30.0)}
        return self.frames[seq], int((START + seq / 30.0) * 1e9), seq

    def _frame(self, t):
        img = np.full((H, W, 3), 90, np.uint8)
        X = cat_path(t)
        box = cat_box(self.world.cal[self.i], X)
        if box is not None:
            cv2.rectangle(img, (int(box[0]), int(box[1])), (int(box[2]), int(box[3])), (40, 40, 40), -1)
        return img


def cat_box(cam, X):
    if X is None:
        return None
    top = project(cam, X + np.array([0, 0.15, 0]))
    foot = project(cam, X - np.array([0, 0.15, 0]))
    if top is None or foot is None:
        return None
    cx, hw = (top[0] + foot[0]) / 2, max(20.0, abs(foot[1] - top[1]) * 0.8)
    b = np.array([cx - hw, min(top[1], foot[1]), cx + hw, max(top[1], foot[1])])
    if b[2] < 0 or b[0] > W or b[3] < 0 or b[1] > H:
        return None
    return np.clip(b, 0, [W - 1, H - 1, W - 1, H - 1])


class FakeDetectLoop:
    """detect_loop.DetectLoop's behaviour on the pretend clock: a look is ready after its scripted time."""

    def __init__(self, det, name="detect"):
        self.world = WORLD[0]
        self.job = None          # (items, extra, started, ready_at, error)
        self.result = None
        self.looks = 0

    def idle(self):
        return self.job is None and self.result is None

    def submit(self, items, extra=None):
        if not self.idle():
            raise RuntimeError("a detection is already running")
        t = self.world.t()
        self.looks += 1
        took = 0.02
        if self.looks == 1 and self.world.first_slow:
            took = self.world.first_slow
        for a, b, s in self.world.slow:
            if a <= t < b:
                took = s
        if self.world.hang_from is not None and t >= self.world.hang_from:
            took = float("inf")
        err = RuntimeError("pretend detection error") if any(a <= t < b for a, b in self.world.fail) else None
        self.job = (items, extra, time.monotonic(), time.monotonic() + took, err)

    def _finish(self):
        items, extra, started, ready, err = self.job
        boxes = None
        if err is None:
            boxes = []
            for i, it in enumerate(items):
                X = cat_path((it[1] / 1e9) - START) if it[2] != -1 else None
                b = cat_box(self.world.cal[i], X)
                boxes.append(np.zeros((0, 5)) if b is None else np.array([[*b, 0.9]]))
        self.result = (items, extra, boxes, err, 1000 * (ready - started))
        self.job = None

    def take(self, timeout=0.0):
        if self.job is not None:
            now = time.monotonic()
            if self.job[3] <= now:
                self._finish()
            elif timeout > 0 and self.job[3] <= now + timeout:
                CLOCK[0].advance(self.job[3] - now)
                self._finish()
            elif timeout > 0:
                CLOCK[0].advance(timeout)
        r, self.result = self.result, None
        return r

    def waiting(self, now=None):
        if self.job is None:
            return 0.0
        now = time.monotonic() if now is None else now
        if self.job[3] <= now:
            return 0.0
        return now - self.job[2]

    def close(self):
        pass


# ---------------------------------------------------------------- the recording
# "-0" and "-0.00" are written without the minus: the sign of a number that rounds to 0 differs between PCs' maths
# libraries (seen on Windows), and the recording only notes a line again when it changed
MINUS_ZERO = re.compile(r"(?<![\w.])-(0(?:\.0+)?)(?![\w.])")


class Recorder:
    def __init__(self, clock):
        self.clock, self.lines, self.last = clock, [], {}

    def add(self, text, key=None):
        text = MINUS_ZERO.sub(r"\1", text)
        if key is not None:
            if self.last.get(key) == text:
                return
            self.last[key] = text
        self.lines.append(f"{1000 * (self.clock.now() - START):8.0f} ms  {text}")


def mm(v):
    return "[" + " ".join(f"{1000 * float(x):.0f}" for x in np.asarray(v).ravel()) + "]"


def pose(T):
    if T is None:
        return "none"
    T = np.asarray(T, float)
    return f"at {mm(T[:3, 3])} rot {mm(T[:3, :3])}"  # rotation in thousandths


def short(p):
    name = Path(str(p)).name
    return re.sub(r"\d+", "#", name) if name.startswith("notice_health_") else name


class FakeVR:
    def __init__(self, *a, **k):
        self.overlays = {}
        self.rec = REC[0]
        self.input = None
        self.ov = FakeOverlayApi(self)
        self.rec.add("vr: connected")

    def add_overlay(self, name, image_path, width_m):
        self.overlays[name] = {"image": str(image_path), "h": name, "shown": False}
        self.rec.add(f"add_overlay {name} {short(image_path)} width {mm([width_m])}")
        return name

    def _refused(self, what, e):
        self.rec.add(f"refused {what}")

    def set_image(self, name, image_path):
        self.overlays[name]["image"] = str(image_path)
        self.rec.add(f"set_image {name} {short(image_path)}", key=("img", name))

    def place(self, name, T, alpha):
        self.overlays[name]["shown"] = alpha > 0
        self.rec.add(f"place {name} {pose(T) if alpha > 0 else 'hidden'} alpha% {100 * float(alpha):.0f}", key=("pl", name))

    def place_on_head(self, name, T, alpha):
        self.overlays[name]["shown"] = alpha > 0
        self.rec.add(f"place_on_head {name} {pose(T) if alpha > 0 else 'hidden'} alpha% {100 * float(alpha):.0f}",
                     key=("ph", name))

    def buzz_pattern(self, hands="LRLR", total_s=1.0, pulse_s=0.15, amplitude=0.6):
        self.rec.add(f"buzz_pattern {hands} total ms {1000 * total_s:.0f} pulse ms {1000 * pulse_s:.0f} "
                     f"strength% {100 * amplitude:.0f}")

    def setup_haptics(self, path, log):
        self.rec.add(f"setup_haptics {Path(str(path)).name}")

    def update_input(self):  # once each time round the loop, in VR runs
        w = WORLD[0]
        if w is not None and w.freeze and w.t() >= w.freeze[0]:
            seconds, w.freeze = w.freeze[1], None
            for _ in range(int(seconds)):
                w.clock.sleep(1.0)

    def raw_to_standing(self):
        return RAW_TO_STANDING.copy()

    def headset(self, *a, **k):
        T = np.eye(4)
        T[:3, 3] = (CAM_TO_RAW @ np.r_[HEAD_CAM, 1.0])[:3]
        return T

    def worn(self):
        return True

    def universe_id(self):
        return 42

    def quit_requested(self):
        return False

    def find_serials(self, *a, **k):
        return {}

    def device_positions(self, *a, **k):
        return {}

    def buzz(self, *a, **k):
        self.rec.add("buzz")

    def stop(self):
        self.rec.add("vr: stopped")


class FakeOverlayApi:
    """The few openvr overlay calls the app's bridge makes itself (restyling the cat's overlays)."""

    def __init__(self, vr):
        self.vr = vr

    def setOverlayWidthInMeters(self, h, w):  # noqa: N802 (openvr's name)
        self.vr.rec.add(f"overlay width {h} {mm([w])}", key=("w", h))

    def setOverlayFromFile(self, h, path):  # noqa: N802
        self.vr.rec.add(f"overlay picture {h} {short(path)}", key=("file", h))


class FakeVoice:
    def __init__(self, *a, **k):
        pass

    def say(self, text, force=False):
        REC[0].add(f"voice: {text}")

    def close(self):
        pass


class NoGpu:
    def __init__(self, *a, **k):
        self.lib = None

    def read(self):
        return {}


class NoPoseModels:
    def __init__(self, *a, **k):
        raise RuntimeError("no pose model in a pretend run")


class IdlePoseModels:  # world "headset_off": the walk's pose model loads, and the walk waits for the headset
    def __init__(self, *a, **k):
        pass


CLOCK, WORLD, REC = [None], [None], [None]


# ---------------------------------------------------------------- scenarios
SCENARIOS = {
    # VR with a saved anchor: the cat walks up to you (the close warning and buzz), sits, moves away and leaves.
    # One camera stops sending for a while, two looks fail, a few take 3 s, the anchor check is due at 30 s (its
    # pose model doesn't load here), and stop_tracker.bat's stop file ends it.
    "vr_saved_anchor": dict(args=[], seconds=None, stop_at=48.0, anchor=True,
                            world=dict(stale={1: (16.0, 20.0)}, fail=[(22.0, 22.3)], slow=[(25.0, 25.3, 3.0)]),
                            keys={}),
    # A look that never comes back (the graphics card stuck): the notice, the dimmed marker, the window still drawn.
    "vr_detection_hangs": dict(args=[], seconds=14.0, anchor=True, world=dict(hang_from=10.0), keys={}),
    # The first look takes 6 s (the card warming up): the tracker keeps going.
    "vr_first_detection_slow": dict(args=[], seconds=12.0, anchor=True, world=dict(first_slow=6.0), keys={}),
    # A camera unplugged for a while (the camera reader's "unplugged" picture).
    "vr_camera_unplugged": dict(args=[], seconds=16.0, anchor=True, world=dict(unplugged={2: (6.0, 11.0)}),
                                keys={}),
    # Three cameras unplugged, then the fourth too, then all back.
    "vr_cameras_all_unplugged": dict(args=[], seconds=16.0, anchor=True,
                                     world=dict(unplugged={0: (5.0, 12.0), 1: (5.0, 12.0), 3: (5.0, 12.0),
                                                           2: (8.0, 12.0)}), keys={}),
    # VR with no saved anchor and a window: the first walk ends at once (its pose model doesn't load here), so the
    # cat can't be shown and the no-anchor notice comes up; a at 6 s tries the walk again, which ends the same way.
    "vr_no_anchor": dict(args=[], seconds=10.0, anchor=False, world={}, keys={6.0: "a"}),
    # The same with the headset off, so the walk waits for it: the no-anchor notice stays hidden while a walk runs.
    # a at 4 s stops the walk (the notice comes up), a at 8 s starts another (it goes again).
    "vr_no_anchor_walk_waits": dict(args=[], seconds=11.0, anchor=False, world=dict(headset_off=True),
                                    keys={4.0: "a", 8.0: "a"}),
    # Capturing, and from 6 s the captures folder can't be written: capturing stops, the tracker keeps going.
    "capture_save_fails": dict(args=["--no-vr", "--capture"], seconds=10.0, anchor=False,
                               world=dict(save_fails_from=6.0), keys={}),
    # The anchor check is due at 31 s, right when a look that took 2.5 s comes back: it's held back, and runs on the
    # next quick look.
    "vr_anchor_check_held": dict(args=[], seconds=36.0, anchor=True, world=dict(slow=[(29.0, 29.1, 2.5)]), keys={}),
    # Started by SteamVR with no window.
    "vr_headless": dict(args=["--headless"], seconds=10.0, anchor=True, world={}, keys={}),
    # Started by SteamVR with no window and no saved anchor: it stops at once.
    "vr_headless_no_anchor": dict(args=["--headless"], seconds=5.0, anchor=False, world={}, keys={}),
    # Desktop only, with a snapshot, then q.
    "no_vr": dict(args=["--no-vr"], seconds=None, anchor=False, world={}, keys={6.0: "s", 12.0: "q"}),
    # Capturing for training, with NO CAT pressed twice (asks, then on), back to normal, then Esc and q.
    "capture_no_cat": dict(args=["--no-vr", "--capture"], seconds=None, anchor=False, world={},
                           keys={4.0: "n", 5.0: "n", 12.0: "n", 16.0: "q"}),
}


def run_scenario(name, spec, prepare=None):
    """Runs one scenario, returns its transcript lines. prepare(ctx), if given, runs once the stand-ins are in place
    and returns the module whose main() to run (test_app_transcript.py starts the tracker through the app's bridge);
    ctx has the clock, the recorder, the temporary my_data and the run module."""
    import capture.camera as camera_mod
    import core.config as config
    from cat_tracker import detect_loop, feet, gpu_stats, run
    from pose import baseline
    from tools import voice, window

    tmp = Path(tempfile.mkdtemp(prefix="cat_transcript_"))
    root = tmp / "top"
    (root / "engine" / "cat_tracker").mkdir(parents=True)
    for sub in ("assets", "input"):
        shutil.copytree(ENGINE / "cat_tracker" / sub, root / "engine" / "cat_tracker" / sub)
    shutil.copytree(REPO / "settings", root / "settings")
    # the pretend cameras, whatever this PC's own camera setup says (its names, keys, devices, rotation)
    cam_cfg = yaml.safe_load((REPO / "settings" / "cameras.yaml").read_text(encoding="utf-8"))
    cams_cfg = cam_cfg["cameras"]
    for k in ("keys", "devices"):
        cams_cfg.pop(k, None)
    cams_cfg.update(ids=[0, 1, 2, 3], names=list(NAMES), width=W, height=H, rotate="none")
    (root / "settings" / "cameras.yaml").write_text(yaml.safe_dump(cam_cfg, sort_keys=False), encoding="utf-8")
    data = root / "my_data"
    cal = write_calibration(data / "calibration")
    if spec["anchor"]:
        (data / "tracker").mkdir(parents=True, exist_ok=True)
        (data / "tracker" / "anchor.json").write_text(json.dumps(
            {"raw_to_camera": RAW_TO_CAM.tolist(), "median_error_m": 0.02, "samples": 300, "spread_m": 2.0,
             "universe_id": 42}), encoding="utf-8")

    clock = Clock()
    rec = Recorder(clock)
    world = World(cal, clock, **spec["world"])
    CLOCK[0], WORLD[0], REC[0] = clock, world, rec

    keys = {START + t: k for t, k in spec["keys"].items()}
    shown = [0]

    def wait_key(_ms=0):
        due = [t for t in keys if t <= clock.now()]
        if due:
            k = keys.pop(min(due))
            rec.add(f"key {k}")
            return 27 if k == "esc" else ord(k)
        return -1

    real_tiles = run.tiles

    def tiles(*a, **k):  # the banner the window shows under the pictures
        banner = a[6] if len(a) > 6 else k.get("banner")
        rec.add("banner: " + " / ".join(str(banner or "").splitlines()), key="banner")
        return real_tiles(*a, **k)

    real_notice = run.render_notice

    def render_notice(path, title, lines=(), **k):  # what a VR notice says (its file name has a random part)
        rec.add(f"notice drawn: {title} / {' / '.join(lines)}")
        return real_notice(path, title, lines, **k)

    def imshow(_win, img):
        shown[0] += 1
        if img is not None:
            rec.add(f"window picture {img.shape[1]}x{img.shape[0]}", key="win")

    if spec.get("stop_at"):
        clock.at(spec["stop_at"], lambda: (data / "tracker").mkdir(parents=True, exist_ok=True)
                 or (data / "tracker" / "stop").write_text("", encoding="utf-8"))

    class FakePopen:
        def __init__(self, cmd, **k):
            rec.add("started process: " + " ".join(Path(cmd[0]).stem.replace("pythonw", "python") if i == 0 else
                                                    ("PID" if c.isdigit() and cmd[i - 1] == "--pid" else c)
                                                    for i, c in enumerate(cmd)))

    def fake_open_cameras(cfg, log, on_open=None):
        return [FakeCamera(i, world) for i in range(len(NAMES))], []

    patches = [
        (time, "monotonic", clock.now), (time, "perf_counter", clock.now),
        (time, "perf_counter_ns", lambda: int(clock.now() * 1e9)),
        (time, "time", lambda: EPOCH + clock.now() - START), (time, "sleep", clock.sleep),
        (config, "REPO_ROOT", root), (config, "DATA", data),
        (feet, "FEET_FILE", data / "tracker" / "feet.json"),
        (run, "open_cameras", fake_open_cameras), (run, "tiles", tiles), (run, "render_notice", render_notice), (camera_mod, "wait_for_any", lambda *a, **k: True),
        (detect_loop, "DetectLoop", FakeDetectLoop), (gpu_stats, "GpuStats", NoGpu),
        (baseline, "prepare_onnxruntime", lambda *a, **k: None), (baseline, "PoseModels", NoPoseModels),
        (run, "CatDetector", lambda *a, **k: object()),
        (voice, "Voice", FakeVoice), (window, "quit_when_closed", lambda *a, **k: None),
        (cv2, "imshow", imshow), (cv2, "waitKey", wait_key), (cv2, "namedWindow", lambda *a, **k: None),
        (cv2, "setMouseCallback", lambda *a, **k: None), (cv2, "destroyAllWindows", lambda: None),
        (run, "subprocess", types.SimpleNamespace(**{**vars(subprocess), "Popen": FakePopen})),
    ]
    from cat_tracker import vrlink
    patches.append((vrlink, "VRLink", FakeVR))
    from cat_tracker import anchor as anc
    real_hold, real_load = anc.AnchorCheck.hold, anc.AnchorCheck._load

    def hold(self, now, why):  # the anchor check held back while the graphics card can't keep up
        rec.add(f"anchor check held back: {why}", key="anchor hold")
        return real_hold(self, now, why)

    def load(self, n):  # the anchor check starting its pose work (its model doesn't load in a pretend run)
        rec.add("anchor check: loading its pose model")
        rec.last.pop("anchor hold", None)
        return real_load(self, n)
    patches += [(anc.AnchorCheck, "hold", hold), (anc.AnchorCheck, "_load", load)]
    if world.save_fails_from is not None:
        real_write_text = Path.write_text

        def write_text(self, *a, **k):  # as if the folder were locked or its drive removed
            if "captures" in self.parts and world.t() >= world.save_fails_from:
                raise PermissionError(13, "Permission denied (pretend)", str(self.name))
            return real_write_text(self, *a, **k)
        patches.append((Path, "write_text", write_text))
    if world.headset_off:
        patches += [(FakeVR, "worn", lambda self: False), (baseline, "PoseModels", IdlePoseModels),
                    (baseline, "CameraPose", IdlePoseModels)]
    saved = [(obj, attr, getattr(obj, attr)) for obj, attr, _ in patches]
    argv = sys.argv
    out = io.StringIO()
    try:
        for obj, attr, val in patches:
            setattr(obj, attr, val)
        sys.argv = ["cat_tracker.run", "--config", str(root / "settings" / "cameras.yaml")] + spec["args"] + (["--seconds", str(spec["seconds"])] if spec["seconds"] else [])
        ctx = types.SimpleNamespace(clock=clock, rec=rec, data=data, root=root, run=run)
        with redirect_stdout(out):
            code = (prepare(ctx) if prepare else run).main()
    finally:
        for obj, attr, val in saved:
            setattr(obj, attr, val)
        sys.argv = argv
        f = getattr(run.main, "crash_file", None)
        if f is not None:
            faulthandler.disable()
            f.close()
            run.main.crash_file = None
        import logging
        for h in logging.getLogger().handlers[:]:
            h.close()
            logging.getLogger().removeHandler(h)
    rec.add(f"main returned {code}")
    rec.add(f"window pictures shown: {shown[0]}")
    files = {}
    for p in sorted(data.rglob("*")):
        rel = p.relative_to(data).as_posix()
        if p.is_dir() or rel.startswith("calibration/") or rel.endswith(".log") or rel == "tracker/anchor.json":
            continue
        k = re.sub(r"\d+", "#", rel)
        files[k] = files.get(k, 0) + 1
    for k, n in files.items():
        rec.lines.append(f"file {k} x{n}")
    shutil.rmtree(tmp, ignore_errors=True)
    return rec.lines


NUM = re.compile(r"~?-?\d+")  # ~: a measurement (compared to within tol), else a count


MEASURED = ("at [", "width [", "alpha% ", "banner: ")  # lines whose numbers are measurements, not counts


def same(a, b, tol=2):
    """Two transcript lines match when their words match and their numbers are within tol. Counts (files, keys,
    the return value) must match exactly; the time at the start and positions may differ by tol."""
    if NUM.sub("#", a) != NUM.sub("#", b):
        return False
    tol_all = tol if any(m in a for m in MEASURED) else 0
    for k, (x, y) in enumerate(zip(NUM.findall(a), NUM.findall(b))):
        allowed = tol if (k == 0 and not a.startswith("file ")) or x.startswith("~") else tol_all
        if abs(int(x.lstrip("~")) - int(y.lstrip("~"))) > allowed:
            return False
    return True


def compare(name, got, want, folder="run_transcript"):
    for i, (g, w) in enumerate(itertools.zip_longest(got, want, fillvalue="<end>")):
        if not same(g, w):
            diff = list(difflib.unified_diff(want[max(0, i - 3):i + 12], got[max(0, i - 3):i + 12], "saved", "now",
                                             lineterm="", n=3))
            raise AssertionError(f"{name}: line {i + 1} differs from tests/data/{folder}/{name}.txt\n"
                                 + "\n".join(diff[:40]) + "\n(if this change is meant, run with --update and show the "
                                 "difference in the pull request)")


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("names", nargs="*")
    ap.add_argument("--update", action="store_true")
    args = ap.parse_args(argv)
    todo = [n for n in SCENARIOS if not args.names or n in args.names]
    DATA.mkdir(parents=True, exist_ok=True)
    for name in todo:
        got = run_scenario(name, SCENARIOS[name])
        path = DATA / f"{name}.txt"
        if args.update or not path.is_file():
            path.write_text("\n".join(got) + "\n", encoding="utf-8")
            print(f"wrote {path.relative_to(ENGINE)} ({len(got)} lines)")
            continue
        compare(name, got, path.read_text(encoding="utf-8").splitlines())
    print(f"ok: {len(todo)} pretend runs of the tracker match their saved transcripts")


if __name__ == "__main__":
    main()
