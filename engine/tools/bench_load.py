"""Measures what the cat tracker costs on this PC: CPU per camera, the per-frame checks, picture decoding,
each step of a detection, graphics memory per model, and the position maths. Read only: no settings change.

Close the tracker and every other camera tool first (it uses the cameras). From the engine folder:
  ..\\.venv\\Scripts\\python.exe -m tools.bench_load
  ..\\.venv\\Scripts\\python.exe -m tools.bench_load --seconds 30

It keeps one picture per camera in my_data/logs/bench/frames.npy while it runs, and deletes it at the end.
The report goes to my_data/logs/bench/bench_<date>-<time>.txt and .json. Numbers are for this PC, these
cameras and this moment; other setups differ.
"""

import argparse
import gc
import json
import logging
import os
import statistics
import subprocess
import sys
import threading
import time
import traceback

import numpy as np

from cat_tracker.loadlog import card_memory_mb, ram_mb, thread_cpu

VARIANTS = {
    "default": {},
    "workspace_small": {"cudnn_conv_use_max_workspace": "0"},
    "heuristic": {"cudnn_conv_algo_search": "HEURISTIC"},
    "heuristic_small_same": {"cudnn_conv_algo_search": "HEURISTIC", "cudnn_conv_use_max_workspace": "0",
                             "arena_extend_strategy": "kSameAsRequested"},
}


# ---- measuring helpers ------------------------------------------------------------------------------

def gpu_mb(pid=None):
    """This process's dedicated graphics memory in MB (Windows' own per-process counter), or None."""
    return card_memory_mb(pid)


def timeit(fn, n):
    """Median and worst milliseconds of fn() over n calls."""
    ts = []
    for _ in range(n):
        t = time.perf_counter()
        fn()
        ts.append(1000 * (time.perf_counter() - t))
    return {"median_ms": round(statistics.median(ts), 3), "worst_ms": round(max(ts), 3), "n": n}


# ---- stages that run in this process ----------------------------------------------------------------

def stage_cameras(cfg, log, seconds):
    """Opens the cameras as the tracker does and measures each capture thread's CPU. Returns (result, frames)."""
    from capture.camera import camera_names, open_cameras, wait_for_any
    cams, errors = open_cameras(cfg, log)
    if errors or not cams:
        raise RuntimeError(f"cameras didn't open: {errors}")
    for c in cams:
        c.start()
    wait_for_any(cams, log)
    time.sleep(3.0)
    names = camera_names(cfg)
    ids = [c._thread.native_id for c in cams]  # noqa: SLF001
    cpu0 = [thread_cpu(i) for i in ids]
    n0 = [c.stats.frames for c in cams]
    p0, t0 = time.process_time(), time.perf_counter()
    main0 = thread_cpu(threading.main_thread().native_id)
    time.sleep(seconds)
    dt = time.perf_counter() - t0
    cpu1 = [thread_cpu(i) for i in ids]
    res = {"seconds": round(dt, 1), "process_cpu_pct_of_one_core": round(100 * (time.process_time() - p0) / dt, 1),
           "main_thread_idle_pct": round(100 * ((thread_cpu(threading.main_thread().native_id) or 0) - (main0 or 0)) / dt, 1),
           "ram_mb": ram_mb(), "cameras": []}
    for k, c in enumerate(cams):
        res["cameras"].append({
            "name": names[k], "state": c.state,
            "frames_per_s": round((c.stats.frames - n0[k]) / dt, 1),
            "thread_cpu_pct_of_one_core": None if cpu0[k] is None or cpu1[k] is None else round(100 * (cpu1[k] - cpu0[k]) / dt, 1),
            "duplicates": c.stats.duplicates, "damaged": c.stats.broken, "read_failures": c.stats.read_failures,
            "mode": {k2: c.readback.get(k2) for k2 in ("width", "height", "fps", "fourcc", "backend")}})
    frames = []
    for c in cams:
        it = c.latest(rotated=False)
        frames.append(None if it is None or it[2] == -1 else it[0].copy())
    for c in cams:
        c.stop()
    return res, frames


def stage_frame_checks(frame, fps):
    """The Python work capture/camera.py does on every frame, timed on a real frame."""
    import cv2
    from capture.camera import jpeg_blocky
    out = {
        "repeat_check": timeit(lambda: frame[::24, ::24].tobytes(), 300),
        "damaged_check": timeit(lambda: jpeg_blocky(frame), 300),
        "flicker_strip": timeit(lambda: cv2.cvtColor(cv2.resize(frame, (32, 24), interpolation=cv2.INTER_AREA),
                                                     cv2.COLOR_BGR2GRAY).mean(axis=1), 300),
    }
    total = sum(v["median_ms"] for v in out.values())
    out["total_ms_per_frame"] = round(total, 3)
    out["pct_of_one_core_per_camera_at_its_fps"] = round(total * fps / 10.0, 1)
    return out


def stage_decode(frame):
    """What decoding one JPEG costs here, full size and reduced (for 'decode only the frames used')."""
    import cv2
    out = {}
    for q in (75, 90):
        ok, jpg = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, q])
        buf = np.frombuffer(jpg.tobytes(), np.uint8)
        out[f"quality_{q}"] = {
            "kb": round(len(buf) / 1024, 1),
            "full_colour": timeit(lambda: cv2.imdecode(buf, cv2.IMREAD_COLOR), 100),
            "half_colour": timeit(lambda: cv2.imdecode(buf, cv2.IMREAD_REDUCED_COLOR_2), 100),
            "quarter_grey": timeit(lambda: cv2.imdecode(buf, cv2.IMREAD_REDUCED_GRAYSCALE_4), 100),
            "eighth_grey": timeit(lambda: cv2.imdecode(buf, cv2.IMREAD_REDUCED_GRAYSCALE_8), 100),
        }
    out["threads_opencv_uses"] = cv2.getNumThreads()
    return out


def stage_tripwire(frames):
    from cat_tracker.tripwire import Tripwire
    h, w = frames[0].shape[:2]
    box = [w * 0.45, h * 0.6, w * 0.55, h * 0.7, 0.9]
    tw = Tripwire()
    tw.set(frames, [box] * len(frames))
    return timeit(lambda: tw.changed(frames), 300)


def stage_locate(cfg, frames):
    """locate() on made-up boxes: the cat at one floor spot seen by every camera."""
    from calibration.room import cameras_in_order
    from capture.camera import camera_keys
    from cat_tracker.locate import locate, outline_box, room_bounds, weak_matches
    from core.config import get, resolve_path
    from fusion.triangulate import Rig
    from tools.calib_room import load_intrinsics
    data_dir = resolve_path(get(cfg, "calibration.dir", "my_data/calibration"))
    keys = camera_keys(cfg)
    with open(data_dir / "room.json", "r", encoding="utf-8") as f:
        room = cameras_in_order(json.load(f), keys)
    intrinsics = load_intrinsics(data_dir, keys)
    rig = Rig(room, intrinsics)
    lc = cfg["cat"].get("locate", {}) or {}
    bounds = room_bounds(rig, float(lc.get("room_margin_m", 0.15)))
    X = np.array([(bounds[0] + bounds[1]) / 2, 0.15, (bounds[2] + bounds[3]) / 2])
    h, w = frames[0].shape[:2]
    boxes = []
    for c in range(len(frames)):
        b = outline_box(room["cameras"][c], intrinsics[c], X, 0.22, 0.15, w, h)
        boxes.append(np.zeros((0, 5)) if b is None else np.array([[*b, 0.9]]))
    seen = sum(len(b) for b in boxes)
    got = locate(rig, boxes, lc, bounds)
    res = {"cameras_with_a_box": seen, "how": got[2],
           "locate": timeit(lambda: locate(rig, boxes, lc, bounds), 300),
           "weak_matches": timeit(lambda: weak_matches(room, intrinsics, boxes, [None] * len(boxes), X, lc, w, h), 300)}
    return res


# ---- stages that run in a fresh process each (clean graphics memory numbers) --------------------------

def child_detector(cfg, frames, variant, looks):
    import cv2
    from cat_tracker.detector import CatDetector
    from core.config import get, resolve_path
    from pose import baseline
    dc = cfg["cat"]["detector"]
    res = {"variant": variant, "model": str(dc["model"]), "gpu_mb_before": gpu_mb(), "ram_mb_before": ram_mb()}
    baseline.prepare_onnxruntime(get(cfg, "onnxruntime", {}) or {})
    dev = int(get(cfg, "gpu.device_id", 0))
    strong = float(dc.get("score", 0.2))
    t = time.perf_counter()
    det = CatDetector({**dc, "score": min(strong, float(dc.get("weak_score", 0.08)))}, resolve_path(dc["model"]),
                      [("CUDAExecutionProvider", {"device_id": dev, **VARIANTS[variant]}), "CPUExecutionProvider"])
    res["load_s"] = round(time.perf_counter() - t, 2)
    res["gpu_mb_loaded"] = gpu_mb()
    t = time.perf_counter()
    first = det(frames)
    res["first_look_ms"] = round(1000 * (time.perf_counter() - t), 1)
    res["boxes_first_look"] = [int(len(b)) for b in first]
    whole = []
    for _ in range(looks):
        t = time.perf_counter()
        det(frames)
        whole.append(1000 * (time.perf_counter() - t))
        time.sleep(0.12)  # about the tracker's full rate, so the card clocks behave as in use
    res["look_ms"] = {"median": round(statistics.median(whole), 1), "worst": round(max(whole), 1),
                      "p90": round(sorted(whole)[int(0.9 * (len(whole) - 1))], 1)}
    res["gpu_mb_after_looks"] = gpu_mb()
    res["ram_mb_after_looks"] = ram_mb()
    if variant == "default":  # the steps inside one look, and a cheaper way to prepare the pictures
        h, w = frames[0].shape[:2]
        s, nh, nw, ph, pw = det._shape(h, w)  # noqa: SLF001
        res["input"] = [len(frames), 3, ph, pw]
        res["input_dtype"] = det.session.get_inputs()[0].type

        def resize():
            return [cv2.resize(f, (nw, nh), interpolation=cv2.INTER_LINEAR) for f in frames]

        small = resize()

        def prep_now():
            x = np.full((len(frames), ph, pw, 3), 114, np.uint8)
            for i, sm in enumerate(small):
                x[i, :nh, :nw] = cv2.LUT(sm, det.lut) if det.lut is not None else sm
            return np.ascontiguousarray(x[..., ::-1].transpose(0, 3, 1, 2), np.float32) / 255.0

        buf = np.empty((len(frames), 3, ph, pw), np.float32)

        def prep_blob():
            buf[:] = 114 / 255.0
            for i, sm in enumerate(small):
                sm2 = cv2.LUT(sm, det.lut) if det.lut is not None else sm
                buf[i, :, :nh, :nw] = cv2.dnn.blobFromImage(sm2, 1 / 255.0, swapRB=True)[0]
            return buf

        x = prep_now()
        res["steps"] = {"resize": timeit(resize, 40), "prepare_now": timeit(prep_now, 40),
                        "prepare_blob": timeit(prep_blob, 40),
                        "prepare_max_difference": float(np.abs(prep_blob() - x).max()),
                        "model_run": timeit(lambda: det.session.run(None, {det._in: x}), 40)}  # noqa: SLF001
        cpu0, t0 = time.process_time(), time.perf_counter()
        for _ in range(30):
            det(frames)
        res["cpu_ms_per_look"] = round(1000 * (time.process_time() - cpu0) / 30, 1)
        res["wall_ms_per_look_back_to_back"] = round(1000 * (time.perf_counter() - t0) / 30, 1)
        # the same model on the processor only (for "a stand-in while the card is busy")
        try:
            cpu_det = CatDetector({**dc, "score": strong}, resolve_path(dc["model"]), ["CPUExecutionProvider"],
                                  require_gpu=False)
            cpu_det(frames)
            res["processor_only_look"] = timeit(lambda: cpu_det(frames), 5)
            crop = [np.ascontiguousarray(f[:480, :480]) for f in frames]
            cpu_det(crop)
            res["processor_only_look_480_crops"] = timeit(lambda: cpu_det(crop), 5)
            del cpu_det
        except Exception as e:  # noqa: BLE001
            res["processor_only_look"] = f"failed: {e}"
        # crops instead of whole pictures on the card (for "look only where the cat is")
        try:
            crop = [np.ascontiguousarray(f[:480, :480]) for f in frames]
            old = det.size
            det.size = 480
            det(crop)
            det(crop)
            res["card_look_480_crops"] = timeit(lambda: det(crop), 30)
            det.size = old
        except Exception as e:  # noqa: BLE001
            res["card_look_480_crops"] = f"failed: {e}"
        res["gpu_mb_after_extra_tests"] = gpu_mb()
    return res


def child_pose(cfg, frames):
    from core.config import get
    from pose import baseline
    res = {"gpu_mb_before": gpu_mb(), "ram_mb_before": ram_mb()}
    baseline.prepare_onnxruntime(get(cfg, "onnxruntime", {}) or {})
    t = time.perf_counter()
    pc = cfg["pose"]
    models = baseline.PoseModels(pc, device=f"cuda:{int(cfg.get('gpu', {}).get('device_id', 0))}")
    res["load_s"] = round(time.perf_counter() - t, 2)
    res["cuda_graph"] = models.graph is not None
    res["gpu_mb_loaded"] = gpu_mb()
    per_cam = [baseline.CameraPose(models, pc) for _ in frames]

    def sighting():
        run = [i for i, f in enumerate(frames) if per_cam[i].detect(f)]
        if run:
            models.pose_batch([frames[i] for i in run], [per_cam[i].bbox for i in run])
        return len(run)

    res["people_found_in_cameras"] = sighting()
    res["one_sighting_all_cameras"] = timeit(sighting, 20)
    res["person_detector_one_camera"] = timeit(lambda: models.det(frames[0]), 20)
    res["gpu_mb_after"] = gpu_mb()
    res["ram_mb_after"] = ram_mb()
    return res


def child_snap(cfg, frames):
    """The second cat model the hard-moment saver loads for its crop search."""
    from cat_tracker import snap
    res = {"gpu_mb_before": gpu_mb()}
    det = snap.make_detector(cfg)
    h, w = frames[0].shape[:2]
    region = [w * 0.4, h * 0.5, w * 0.5, h * 0.6]
    snap.crop_box(det, frames[0], region)
    res["gpu_mb_loaded_and_used"] = gpu_mb()
    res["crop_search"] = timeit(lambda: snap.crop_box(det, frames[0], region), 20)
    return res


def run_child(stage, variant, frames_path, looks):
    cmd = [sys.executable, "-m", "tools.bench_load", "--stage", stage, "--variant", variant, "--frames",
           str(frames_path), "--looks", str(looks)]
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    for line in p.stdout.splitlines():
        if line.startswith("RESULT "):
            return json.loads(line[7:])
    return {"failed": (p.stderr or p.stdout)[-1500:]}


def gpu_card():
    try:
        from cat_tracker.gpu_stats import GpuStats, describe
        return describe(GpuStats(0).read())
    except Exception as e:  # noqa: BLE001
        return f"not read ({e})"


def main():
    ap = argparse.ArgumentParser(description="Measure the cat tracker's load")
    ap.add_argument("--seconds", type=float, default=20, help="how long to watch the cameras")
    ap.add_argument("--looks", type=int, default=60, help="detections per timing")
    ap.add_argument("--stage", help=argparse.SUPPRESS)
    ap.add_argument("--variant", default="default", help=argparse.SUPPRESS)
    ap.add_argument("--frames", help=argparse.SUPPRESS)
    args = ap.parse_args()
    from cat_tracker import settings
    cfg = settings.load(None, None)

    if args.stage:  # a fresh process for one model, so its graphics memory is its own
        frames = list(np.load(args.frames))
        fn = {"det": lambda: child_detector(cfg, frames, args.variant, args.looks),
              "pose": lambda: child_pose(cfg, frames), "snap": lambda: child_snap(cfg, frames)}[args.stage]
        try:
            res = fn()
        except Exception:  # noqa: BLE001
            res = {"failed": traceback.format_exc()[-1500:]}
        print("RESULT " + json.dumps(res, default=str), flush=True)
        return 0

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    log = logging.getLogger("bench")
    from core.config import resolve_path
    out_dir = resolve_path("my_data/logs/bench")
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    rep = {"when": stamp, "logical_cores": os.cpu_count(), "python": sys.version.split()[0],
           "graphics_card_at_start": gpu_card()}

    def stage(name, fn):
        log.info("Measuring: %s ...", name)
        try:
            rep[name] = fn()
        except Exception:  # noqa: BLE001
            rep[name] = {"failed": traceback.format_exc()[-1500:]}
            log.warning("  %s failed (see the report)", name)

    frames = []

    def cameras():
        nonlocal frames
        res, got = stage_cameras(cfg, log, args.seconds)
        frames = [f for f in got if f is not None]
        return res

    stage("cameras", cameras)
    if not frames:
        log.error("No camera pictures: is the tracker or another camera tool still open?")
    else:
        fps = max((c.get("frames_per_s") or 0) for c in rep["cameras"].get("cameras", [{}])) or 120
        stage("per_frame_checks", lambda: stage_frame_checks(frames[0], fps))
        stage("decode_one_jpeg", lambda: stage_decode(frames[0]))
        stage("tripwire_all_cameras", lambda: stage_tripwire(frames))
        stage("locate", lambda: stage_locate(cfg, frames))
        frames_path = out_dir / "frames.npy"
        log.info("Keeping one picture per camera in %s while measuring (deleted at the end)", frames_path)
        np.save(frames_path, np.stack(frames))
        try:
            for v in VARIANTS:
                stage(f"detector_{v}", lambda v=v: run_child("det", v, frames_path, args.looks))
            stage("pose_model", lambda: run_child("pose", "default", frames_path, args.looks))
            stage("hard_moment_crop_model", lambda: run_child("snap", "default", frames_path, args.looks))
        finally:
            frames_path.unlink(missing_ok=True)
    rep["graphics_card_at_end"] = gpu_card()
    gc.collect()
    text = json.dumps(rep, indent=2, default=str)
    (out_dir / f"bench_{stamp}.json").write_text(text, encoding="utf-8")
    (out_dir / f"bench_{stamp}.txt").write_text(text, encoding="utf-8")
    print(text)
    log.info("Report: %s", out_dir / f"bench_{stamp}.txt")
    return 0


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    os._exit(code)  # the cameras are free for the next tool at once
