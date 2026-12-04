"""Cat detection in its own thread, so a slow detection doesn't hold up everything else.

When another program (often a heavy VRChat world) keeps the graphics card busy, one detection can take
seconds instead of ~30 ms (Nov 2026 logs: up to 7-12 s). Before, the whole tracker waited for it: the marker,
the close warning's arrow and VRChat's offset stopped following your head, and the watchdog showed
"not responding". Now the main loop hands the cameras' pictures to this thread and carries on at
overlay.update_hz with the last known position. It takes the boxes when they're ready.

While a detection is still running, waiting() says for how long, so the tracker can say the cat's position
may be out of date (health.detector_wait_s) instead of looking as if all is well.

One detection at a time: a new one is only handed over once the last result has been taken.
"""

import threading
import time

import numpy as np


class DetectLoop:
    def __init__(self, det, name="detect"):
        self.det = det
        self.cv = threading.Condition()
        self.job = None        # (items, extra) waiting to start
        self.result = None     # (items, extra, boxes or None, error or None, ms)
        self.started = None    # time.monotonic() the running detection started, else None
        self.closed = False
        self.thread = threading.Thread(target=self._run, name=name, daemon=True)
        self.thread.start()

    def idle(self):
        """True when nothing is running or waiting to be taken: a new detection can be handed over."""
        with self.cv:
            return self.job is None and self.started is None and self.result is None

    def submit(self, items, extra=None):
        """Start detecting on items (each camera's (frame, t_ns, seq)). extra comes back with the result."""
        with self.cv:
            if not (self.job is None and self.started is None and self.result is None):
                raise RuntimeError("a detection is already running")
            self.job = (items, extra)
            self.started = time.monotonic()  # counted from now: the wait the person sees
            self.cv.notify()

    def take(self, timeout=0.0):
        """The finished detection as (items, extra, boxes, error, ms), or None if it isn't done yet.
        timeout: wait up to this many seconds for one that's running (a usual detection is done well within
        one update, so the tracker waits that long and only carries on without it when the card is busy)."""
        with self.cv:
            if self.result is None and timeout > 0 and (self.job is not None or self.started is not None):
                self.cv.wait_for(lambda: self.result is not None, timeout)
            r, self.result = self.result, None
            return r

    def waiting(self, now=None):
        """Seconds the current detection has been running (0 when none is)."""
        with self.cv:
            if self.started is None:
                return 0.0
            return (time.monotonic() if now is None else now) - self.started

    def close(self):
        with self.cv:
            self.closed = True
            self.cv.notify()

    def _run(self):
        while True:
            with self.cv:
                while self.job is None and not self.closed:
                    self.cv.wait()
                if self.closed:
                    return
                items, extra = self.job
                self.job = None
            t = time.perf_counter()
            boxes = err = None
            try:
                # an unplugged camera's stand-in picture (seq -1) isn't run through the model: no boxes there
                use = [i for i, it in enumerate(items) if it[2] != -1]
                found = self.det([items[i][0] for i in use]) if use else []
                boxes = [np.zeros((0, 5)) for _ in items]
                for i, b in zip(use, found):
                    boxes[i] = b
            except Exception as e:  # noqa: BLE001 - handed back: the main loop logs it and keeps running
                err = e
            ms = 1000 * (time.perf_counter() - t)
            with self.cv:
                self.result = (items, extra, boxes, err, ms)
                self.started = None
                self.cv.notify_all()
