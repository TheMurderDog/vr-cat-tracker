"""Recorded pretend runs of the tracker as the app starts it (through cat_app.bridge), compared with saved transcripts.

The app's screens show the status the bridge builds (cat_app/bridge.py STATE, what cat_app.link hands the app).
The clean-up will change how that status is built (review order step 28), so this records it: the same pretend world
as test_run_transcript.py, started through bridge.install_hooks(), with the app's buttons pressed at scripted
moments (snapshot, capture, re-anchor, test buzz, clear heatmap, stop) and the app's settings and marker look
changed mid-run. Recorded: the status once a pretend second when it changed (without pid, t and started), plus
the same SteamVR calls, voice lines and files as test_run_transcript.py.

Not covered: bridge.main's own start and end (the shared memory blocks, the threads that serve the app, the
final "finished" status), as those run on real time. The status here is what Serve.status() would send.

Each scenario runs in its own Python process, since the bridge's hooks stay in place once installed.
Decimal numbers are written in thousandths with a ~ in front and may differ by 2; counts must match.

Run from engine/:
  python tests/test_app_transcript.py            compare with tests/data/app_transcript/*.txt
  python tests/test_app_transcript.py --update   write them again (only when a change in behaviour is meant)
  python tests/test_app_transcript.py NAME       one scenario"""
import argparse
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent
ENGINE = HERE.parent
DATA = HERE / "data" / "app_transcript"
sys.path.insert(0, str(ENGINE))
sys.path.insert(0, str(HERE))

SCENARIOS = {
    # VR with a saved anchor: the same walk-up, sit and leave as the tracker's own transcript, with the app's
    # buttons: test buzz, a snapshot, capture on and off, a settings change (closer warning distances), a marker
    # colour change, clear heatmap, a re-anchor (its pose model doesn't load here, so the walk ends at once), stop.
    "app_vr": dict(args=[], seconds=None, anchor=True, world=dict(stale={1: (16.0, 20.0)}), keys={},
                   buttons={2.5: "buzz", 4.0: "snapshot", 7.0: "capture", 11.0: "capture", 24.0: "clear_heatmap",
                            27.0: "anchor", 38.0: "stop"},
                   settings_at={13.0: {"alert": {"radius_m": 1.4, "underfoot_m": 0.6}, "buzz_style": "rising"}},
                   style_at={9.0: {"cat": {"colour": "#3080ff", "size": 1.2}, "arrow": {"opacity": 0.5}}}),
    # The tracker's loop held up for 5 s at 6 s (a SteamVR call that doesn't return): the status keeps coming from
    # its own thread, with loop_s counting up, so the app can say the tracker isn't responding.
    "app_loop_freezes": dict(args=[], seconds=14.0, anchor=True, world=dict(freeze=(6.0, 5)), keys={},
                             buttons={}, settings_at={}, style_at={}),
    # From 10 s a look doesn't come back (the graphics card stuck): the status carries the detection's wait.
    "app_detection_hangs": dict(args=[], seconds=16.0, anchor=True, world=dict(hang_from=10.0), keys={},
                                buttons={}, settings_at={}, style_at={}),
    # Desktop only (no SteamVR): what the app shows without the headset, then stop.
    "app_no_vr": dict(args=["--no-vr"], seconds=None, anchor=False, world={}, keys={},
                      buttons={10.0: "stop"}, settings_at={}, style_at={}),
}


class OnePass(BaseException):
    """Ends watch_style after one look at the app's files (it loops forever otherwise)."""


def thousandths(x):
    if isinstance(x, bool) or x is None or isinstance(x, (int, str)):
        return x
    if isinstance(x, float):
        return f"~{round(x * 1000)}"
    if isinstance(x, dict):
        return {k: thousandths(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [thousandths(v) for v in x]
    return str(x)


def run_one(name):
    """In this process: run one scenario through the bridge and print its transcript as JSON."""
    import test_run_transcript as trt
    spec = SCENARIOS[name]

    def prepare(ctx):
        from cat_app import bridge
        from cat_app.extras import Heatmap
        clock, rec = ctx.clock, ctx.rec
        app_data = ctx.data / "app"
        bridge.APP_DATA = app_data
        bridge.HEAT = Heatmap(app_data / "heatmap.json")

        class PretendTimer:  # the snapshot button's "press s in 0.8 s", on the pretend clock
            def __init__(self, delay, fn):
                self.delay, self.fn = delay, fn

            def start(self):
                clock.at(clock.now() - trt.START + self.delay, self.fn)

        threading.Timer = PretendTimer
        one_pass = [False]
        real_sleep = clock.sleep

        def sleep(s):
            if one_pass[0]:
                raise OnePass
            real_sleep(s)
        import time
        time.sleep = sleep

        def look_at_app_files():  # one round of bridge.watch_style, as its thread would
            one_pass[0] = True
            try:
                bridge.watch_style()
            except OnePass:
                pass
            finally:
                one_pass[0] = False

        def write(path, data):
            app_data.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data), encoding="utf-8")
            os.utime(path, (clock.now(), clock.now()))  # a new modified time, so the bridge sees the change

        for t, s in spec["settings_at"].items():
            clock.at(t, lambda s=s: (write(bridge.settings_file(), s), look_at_app_files()))
        for t, s in spec["style_at"].items():
            clock.at(t, lambda s=s: (write(bridge.style_file(), s), look_at_app_files()))
        for t, cmd in spec["buttons"].items():
            clock.at(t, lambda cmd=cmd: (rec.add(f"app button: {cmd}"), bridge.handle(cmd)))

        last = [None, -1]

        def status():
            second = int(clock.now() - trt.START)
            if second == last[1]:
                return
            last[1] = second
            bridge.refresh_live()
            with bridge.LOCK:
                st = {k: v for k, v in bridge.STATE.items() if k not in ("pid", "t", "started")}
                text = json.dumps(thousandths(st), sort_keys=True)
            if text != last[0]:
                last[0] = text
                rec.add("status: " + text)
        clock.on_advance.append(status)
        look_at_app_files()
        return bridge.install_hooks()

    lines = trt.run_scenario(name, spec, prepare)
    sys.stdout.write("\n@@TRANSCRIPT@@\n" + json.dumps(lines) + "\n")


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("names", nargs="*")
    ap.add_argument("--update", action="store_true")
    ap.add_argument("--one", help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    if args.one:
        run_one(args.one)
        return
    import test_run_transcript as trt
    todo = [n for n in SCENARIOS if not args.names or n in args.names]
    DATA.mkdir(parents=True, exist_ok=True)
    for name in todo:
        p = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--one", name], cwd=ENGINE,
                           capture_output=True, text=True, env=dict(os.environ, CAT_TRACKER_TEST="1"))
        if p.returncode != 0 or "@@TRANSCRIPT@@" not in p.stdout:
            raise AssertionError(f"{name}: the pretend run stopped\n{(p.stdout + p.stderr)[-4000:]}")
        got = json.loads(p.stdout.split("@@TRANSCRIPT@@", 1)[1])
        path = DATA / f"{name}.txt"
        if args.update or not path.is_file():
            path.write_text("\n".join(got) + "\n", encoding="utf-8")
            print(f"wrote {path.relative_to(ENGINE)} ({len(got)} lines)")
            continue
        trt.compare(name, got, path.read_text(encoding="utf-8").splitlines(), folder="app_transcript")
    print(f"ok: {len(todo)} pretend runs through the app's bridge match their saved transcripts")


if __name__ == "__main__":
    main()
