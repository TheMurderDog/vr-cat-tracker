"""Log lines naming steps that held the tracker up (review step 10b).

On Dec 3 2026 the main loop froze for 13 s while the graphics card was overloaded, and the log didn't say what
the loop was doing. These lines time the suspects: each anchor check sighting, loading the pose model, each
anchor walk step, and the SteamVR calls. A step over limit_s (0.5 s) gets a warning; while one keeps being slow,
at most one line every_s (5 s) per kind, with a count of the others. Measuring only: nothing here changes what
the tracker does.
"""

import threading
import time


class SlowLog:
    def __init__(self, log, limit_s=0.5, every_s=5.0):
        self.log, self.limit_s, self.every_s = log, float(limit_s), float(every_s)
        self.last = {}  # what -> (when its last line was written, how many slow ones since)
        self.lock = threading.Lock()  # SteamVR calls also come from the VRChat thread

    def took(self, what, seconds, detail=""):
        """Logs `what took N s` when seconds is over limit_s. Returns True when it was."""
        if seconds <= self.limit_s:
            return False
        now = time.monotonic()
        with self.lock:
            last, more = self.last.get(what, (None, 0))
            if last is not None and now - last < self.every_s:
                self.last[what] = (last, more + 1)
                return True
            self.last[what] = (now, 0)
        extra = f" ({more} more over {self.limit_s:g} s since the last line)" if more else ""
        self.log.warning("Slow: %s took %.2f s%s%s", what, seconds, f", {detail}" if detail else "", extra)
        return True
