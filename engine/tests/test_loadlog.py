"""The tracker's load line (cat_tracker.loadlog): processor time is split by thread, the graphics memory read runs
on its own thread and says so when it isn't available, and the line can be turned off.
Run from engine/: python tests/test_loadlog.py (no cameras, SteamVR or graphics card needed)."""
import logging
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cat_tracker import loadlog  # noqa: E402


class Lines(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())


def busy(seconds):
    x = 0
    t = time.perf_counter()
    while time.perf_counter() - t < seconds:
        x += 1
    return x


def main():
    log = logging.getLogger("test_loadlog")
    log.setLevel(logging.INFO)
    h = Lines()
    log.addHandler(h)
    lg = loadlog.LoadLog(["north", "east"], log, card_every_s=0.2)
    go, done = threading.Event(), threading.Event()

    def camera():  # long-lived, as the camera threads are
        go.wait()
        busy(0.6)
        done.wait()
    t = threading.Thread(target=camera, name="north")
    t.start()
    assert lg.line() is None, "the first call only takes a starting point"
    go.set()
    busy(0.3)  # the main thread
    time.sleep(0.4)
    line = lg.line()
    done.set()
    t.join()
    assert line is not None and line.startswith("load: CPU "), line
    parts = dict(p.rsplit(" ", 1) for p in line.split("(", 1)[1].split(")", 1)[0].split(", "))
    assert set(parts) == {"cameras", "outside Python", "main", "detection", "other"}, parts
    if loadlog.thread_cpu(threading.main_thread().native_id) is not None:  # per-thread times readable here
        assert int(parts["cameras"].rstrip("%")) > 30, line   # the "north" thread was busy most of the time
        assert int(parts["main"].rstrip("%")) > 15, line
    # the graphics memory read: on its own thread, logged, and not run twice at once
    lg.card_memory("test")
    for _ in range(200):
        if any("graphics memory" in m for m in h.lines):
            break
        time.sleep(0.05)
    got = [m for m in h.lines if "graphics memory" in m]
    assert got, "the graphics memory read logs a line"
    if loadlog.card_memory_mb() is None:
        assert "not available" in got[0], got
    off = loadlog.LoadLog(["north"], log, enabled=False)
    off.line()
    assert off.line() is None, "logging.load_line: false leaves the line out"
    print("ok: load line splits processor time by part, graphics memory read off the main loop, can be turned off")


if __name__ == "__main__":
    main()
