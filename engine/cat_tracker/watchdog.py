"""Shows a notice in VR (and buzzes the controllers) if the cat tracker stops unexpectedly.

When the tracker crashes, is killed or freezes, its overlays disappear with it, and an empty room
looks exactly like a stopped tracker. So the tracker starts this small separate process, which
watches it through my_data/tracker/heartbeat.json and its process id:

  - the tracker closes on purpose (q, stop_tracker.bat, SteamVR closing): it writes "stopped", and
    this quietly exits too;
  - the tracker's process is gone without that, or its heartbeat is older than hang_s (longer while it
    says a slow step is running: grace_until): a notice "Cat tracker stopped" in front of you, and one
    buzz pattern;
  - the notice stays until the tracker runs again (restart_tracker.bat or run_tracker.bat), you run
    stop_tracker.bat, or SteamVR closes; after a short freeze it stays at least MIN_SHOW_S, so it can be read;
  - with VRChat (the tracker's --osc), meanwhile CatVisible and CatNear false go to the avatar twice a second, so
    its cat doesn't stay where it was last seen (VRChat keeps the last values it got).

Started by run.py (health.watchdog in settings/cat_tracker.yaml); not meant to be run by hand.
  python -m cat_tracker.watchdog --pid 1234 [--hang-s 3] [--osc-host 127.0.0.1 --osc-port 9000]
"""

import argparse
import json
import logging
import os
import socket
import time
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
STATE = HERE.parent.parent / "my_data" / "tracker"   # the same folder run.py uses
HEARTBEAT = STATE / "heartbeat.json"
STOP = STATE / "stop"


def pid_alive(pid):
    """True while process pid is running. (On Windows, os.kill(pid, 0) would send it Ctrl+C, so not that.)"""
    if os.name == "nt":
        import ctypes
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        ok = k.GetExitCodeProcess(h, ctypes.byref(code))
        k.CloseHandle(h)
        return bool(ok) and code.value == 259  # STILL_ACTIVE
    try:
        os.kill(int(pid), 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


# what a tracker's exit code says when it vanished without closing on purpose (Windows codes, shown in hex)
EXIT_CODES = {
    0xC0000005: "access violation: a crash inside native code (a camera, graphics or SteamVR library)",
    0xC0000409: "fast-fail: native code stopped itself (often a graphics or CUDA library)",
    0xC0000374: "heap corruption inside native code",
    0xC00000FD: "stack overflow",
    0xC000013A: "closed from its console window (Ctrl+C or the window's X)",
    0xC0000142: "it couldn't start (a library failed to load)",
    1: "a Python error (the tracker's log or bridge.log should have the traceback)",
}


def describe_exit(code):
    """Readable text for a tracker exit code, e.g. '0xC0000005 (access violation: ...)'."""
    if code is None:
        return "exit code unknown"
    code &= 0xFFFFFFFF
    text = EXIT_CODES.get(code)
    shown = f"0x{code:08X}" if code > 0xFFFF else str(code)
    return f"exit code {shown}" + (f" ({text})" if text else "")


class Watched:
    """The tracker's process, held open from the start so its exit code can still be read after it's gone.
    Falls back to pid_alive() where that isn't possible."""

    def __init__(self, pid):
        self.pid, self.h = int(pid), None
        if os.name == "nt":
            import ctypes
            self.k = ctypes.windll.kernel32
            self.h = self.k.OpenProcess(0x1000, False, self.pid) or None  # PROCESS_QUERY_LIMITED_INFORMATION

    def _code(self):
        import ctypes
        code = ctypes.c_ulong()
        return code.value if self.k.GetExitCodeProcess(self.h, ctypes.byref(code)) else None

    def alive(self):
        if self.h is None:
            return pid_alive(self.pid)
        return self._code() == 259  # STILL_ACTIVE

    def exit_code(self):
        if self.h is None:
            return None
        c = self._code()
        return None if c == 259 else c


def read_heartbeat(path=HEARTBEAT):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


MIN_SHOW_S = 4.0  # a notice stays up at least this long, so a short freeze's notice can be read


def steady(hb, last):
    """The heartbeat to judge by: this read, or the last good one if this read failed. On Windows a read can
    fail at the moment the tracker replaces the file, which showed the frozen notice for one check (half a
    second). A real freeze still shows: the last good heartbeat gets older than hang_s like any other."""
    return last if hb is None else hb


def verdict(hb, pid, alive, hang_s, now):
    """What to do, from the heartbeat and whether the tracker process is alive:
    "exit" (closed on purpose, or a newer tracker took over), "stopped", "frozen" or "ok"."""
    if hb is not None and hb.get("pid") != pid:
        return "exit"
    if hb is not None and hb.get("state") == "stopped":
        return "exit"
    if not alive:
        return "stopped"
    if hb is None or now > max(float(hb.get("t", 0)) + hang_s, float(hb.get("grace_until", 0) or 0)):
        return "frozen"
    return "ok"


def keep_notice(vr, image, T):
    """Make the watchdog's notice show `image` at T, or hide it when image is None. Called on every check, not
    only when the verdict changes: SteamVR turns an overlay call down now and then (since PR #24 that's skipped,
    not raised), and a notice that was turned down once must still appear. Both calls are cheap when nothing
    changed. True once the overlay is as wanted."""
    if image is None:
        vr.place_on_head("watchdog", None, 0)
        return not vr.overlays["watchdog"]["shown"]
    ok = vr.set_image("watchdog", image) is not False
    vr.place_on_head("watchdog", T, 0.95)
    return ok and vr.overlays["watchdog"]["shown"]


def main():
    ap = argparse.ArgumentParser(description="Cat tracker watchdog")
    ap.add_argument("--pid", type=int, required=True)
    ap.add_argument("--hang-s", type=float, default=3.0)
    ap.add_argument("--no-buzz", action="store_true")
    ap.add_argument("--osc-host", help="VRChat's OSC address, when the tracker sends to it (--osc)")
    ap.add_argument("--osc-port", type=int, default=9000)
    ap.add_argument("--osc-prefix", default="/avatar/parameters/")
    args = ap.parse_args()
    log_dir = HERE.parent.parent / "my_data" / "logs" / "cat_tracker"
    log_dir.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(filename=str(log_dir / "watchdog.log"), level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    log = logging.getLogger("watchdog")
    log.info("Watching the cat tracker (pid %d)", args.pid)

    from cat_tracker.notice import render
    from cat_tracker.vrlink import VRLink
    try:
        vr = VRLink()
    except Exception as e:  # noqa: BLE001
        log.error("SteamVR not available (%s); nothing to watch for", e)
        return 1
    if not args.no_buzz:
        vr.setup_haptics(HERE / "input" / "actions.json", log)
    images = {
        "stopped": render(STATE / "notice_stopped.png", "CAT TRACKER STOPPED",
                          ["Your pet is NOT being tracked.", "Restart it: restart_tracker.bat or run_tracker.bat",
                           "Or run stop_tracker.bat to hide this."]),
        "frozen": render(STATE / "notice_frozen.png", "CAT TRACKER NOT RESPONDING",
                         ["Your pet may NOT be tracked.", "Restart it: restart_tracker.bat or run_tracker.bat",
                          "Or run stop_tracker.bat to hide this."]),
    }
    vr.add_overlay("watchdog", images["stopped"], 0.6)
    T = np.eye(4)
    T[:3, 3] = [0.0, -0.1, -1.2]  # a little below the middle of your view, 1.2 m away
    shown = None
    shown_at = 0.0
    hb = None
    proc = Watched(args.pid)
    hide = OscHide(args.osc_host, args.osc_port, args.osc_prefix, log) if args.osc_host else None
    try:
        while True:
            if vr.quit_requested():
                log.info("SteamVR is closing")
                break
            vr.update_input()
            hb = steady(read_heartbeat(), hb)
            v = verdict(hb, args.pid, proc.alive(), args.hang_s, time.time())
            if v == "exit":
                log.info("The tracker closed normally, or a new one started; done")
                break
            if v in ("stopped", "frozen"):
                if hide is not None:
                    hide.send()
                if shown != v:
                    log.warning("Tracker %s: showing the notice%s", v,
                                f" ({describe_exit(proc.exit_code())})" if v == "stopped" else "")
                    if shown is None and not args.no_buzz:
                        vr.buzz_pattern("LRLRLR", 1.5, 0.2, 0.8)
                    shown = v
                    shown_at = time.monotonic()
                if STOP.exists():  # stop_tracker.bat with no tracker left to read it: hide and finish
                    STOP.unlink(missing_ok=True)
                    log.info("Dismissed with stop_tracker.bat")
                    break
            elif shown is not None and time.monotonic() - shown_at >= MIN_SHOW_S:  # it came back from a freeze
                log.info("Tracker responding again")
                shown = None
            # on every check, so a call SteamVR turned down is tried again (both ways: showing and hiding)
            keep_notice(vr, images[shown] if shown else None, T)
            time.sleep(0.5)
    finally:
        if hide is not None:
            hide.close()
        vr.stop()
    return 0


class OscHide:
    """Sends the avatar's cat as hidden (osc.hide_messages) to VRChat's OSC address. UDP to the address the
    tracker itself used; nothing is listened for."""

    def __init__(self, host, port, prefix, log):
        from cat_tracker.osc import hide_messages
        self.addr, self.log = (host, int(port)), log
        self.msgs = hide_messages(prefix)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.said = False

    def send(self):
        try:
            for m in self.msgs:
                self.sock.sendto(m, self.addr)
            if not self.said:
                self.log.info("Sending the avatar's cat as hidden to VRChat (%s:%d) while the tracker is out",
                              *self.addr)
                self.said = True
        except OSError:
            pass  # VRChat closed: nothing to hide it in

    def close(self):
        self.sock.close()


if __name__ == "__main__":
    raise SystemExit(main())
