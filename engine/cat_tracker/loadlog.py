"""What the tracker itself costs this PC, for its 5-second log: processor time per part, RAM, and the graphics
memory this process holds. Measuring only: nothing here changes what the tracker does.

The processor line splits the tracker's own CPU time into the camera threads, the main loop, the detection thread,
other Python threads, and work outside Python's threads (mostly Windows' own picture decoding for the cameras):

    load: CPU 331% of one core (cameras 56%, outside Python 241%, main 21%, detection 11%, other 2%) | RAM 1.9 GB

Graphics memory: Windows keeps a counter for each process (what Task Manager shows as "Dedicated GPU memory").
Reading it takes about a second, so it is read on its own thread, not on the main loop, at the moments asked for
(after a model loads) and every 5 minutes. NVML's whole-card number (gpu_stats.py) includes every other program.
Only on Windows; elsewhere the line says it isn't available.

Numbers are for this PC and this moment; other setups differ. logging.load_line: false turns the line off.
"""

import ctypes
import os
import subprocess
import threading
import time

OTHER, MAIN, DETECT = "other", "main", "detection"


def thread_cpu(native_id):
    """CPU seconds (user + kernel) one thread of this process has used so far, or None."""
    if not native_id:
        return None
    if os.name == "nt":
        k = ctypes.windll.kernel32
        k.OpenThread.restype = ctypes.c_void_p
        h = k.OpenThread(0x0800, False, int(native_id))  # THREAD_QUERY_LIMITED_INFORMATION
        if not h:
            return None
        t = [ctypes.c_ulonglong() for _ in range(4)]
        k.GetThreadTimes.argtypes = [ctypes.c_void_p] + [ctypes.POINTER(ctypes.c_ulonglong)] * 4
        ok = k.GetThreadTimes(ctypes.c_void_p(h), *[ctypes.byref(x) for x in t])
        k.CloseHandle.argtypes = [ctypes.c_void_p]
        k.CloseHandle(ctypes.c_void_p(h))
        return (t[2].value + t[3].value) / 1e7 if ok else None
    try:  # Linux: utime and stime, in clock ticks (fields 14 and 15, after the name in brackets)
        with open(f"/proc/self/task/{int(native_id)}/stat", encoding="ascii") as f:
            fields = f.read().rsplit(")", 1)[1].split()
        return (int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, IndexError):
        return None


def card_memory_mb(pid=None):
    """This process's dedicated graphics memory in MB (Windows' per-process counter), or None. Takes about 1 s."""
    if os.name != "nt":
        return None
    pid = os.getpid() if pid is None else pid
    cmd = ("$s=(Get-Counter '\\GPU Process Memory(pid_%d_*)\\Dedicated Usage' -ErrorAction SilentlyContinue)."
           "CounterSamples; if($s){($s|Measure-Object CookedValue -Sum).Sum}else{'none'}" % pid)
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd], capture_output=True,
                             text=True, timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        out = out.strip()
        return None if not out or out == "none" else float(out.replace(",", ".")) / 2**20
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def ram_mb():
    try:
        from cat_app.perf import memory_mb
        return memory_mb()
    except Exception:  # noqa: BLE001
        return None


class LoadLog:
    def __init__(self, camera_names, log, card_every_s=300.0, enabled=True):
        self.cameras = set(camera_names)
        self.log = log
        self.enabled = enabled
        self.card_every_s = float(card_every_s)
        self.card_at = None            # time.monotonic() of the last graphics memory read asked for
        self.card_busy = threading.Lock()
        self.last = None               # (time, process CPU, {native_id: (group, CPU)})

    def group(self, t):
        if t is threading.main_thread():
            return MAIN
        if t.name in self.cameras:
            return "cameras"
        if t.name == "detect":
            return DETECT
        return OTHER

    def _sample(self):
        per = {}
        for t in threading.enumerate():
            c = thread_cpu(getattr(t, "native_id", None))
            if c is not None:
                per[t.native_id] = (self.group(t), c)
        return time.monotonic(), time.process_time(), per

    def line(self):
        """The load line for the 5-second log (CPU since the last call), or None the first time and when off.
        Also asks for the graphics memory every card_every_s."""
        if not self.enabled:
            return None
        now, total, per = self._sample()
        prev, self.last = self.last, (now, total, per)
        if self.card_at is not None and now - self.card_at >= self.card_every_s:
            self.card_memory("every %.0f minutes" % (self.card_every_s / 60))
        if prev is None or now - prev[0] <= 0:
            return None
        dt = now - prev[0]
        groups = {"cameras": 0.0, MAIN: 0.0, DETECT: 0.0, OTHER: 0.0}
        for nid, (g, c) in per.items():
            if nid in prev[2]:
                groups[g] += max(0.0, c - prev[2][nid][1])
        whole = max(0.0, total - prev[1])
        outside = max(0.0, whole - sum(groups.values()))
        parts = [("cameras", groups["cameras"]), ("outside Python", outside), ("main", groups[MAIN]),
                 ("detection", groups[DETECT]), ("other", groups[OTHER])]
        text = "load: CPU %.0f%% of one core (%s)" % (100 * whole / dt,
                                                     ", ".join("%s %.0f%%" % (k, 100 * v / dt) for k, v in parts))
        ram = ram_mb()
        if ram is not None:
            text += " | RAM %.2f GB" % (ram / 1024)
        return text

    def card_memory(self, when):
        """Read this process's graphics memory on its own thread and log it (skipped while a read is running)."""
        if not self.enabled:
            return
        self.card_at = time.monotonic()
        if not self.card_busy.acquire(blocking=False):
            return

        def read():
            try:
                mb = card_memory_mb()
                if mb is None:
                    self.log.info("  load: graphics memory used by the tracker (%s): not available on this PC", when)
                else:
                    self.log.info("  load: graphics memory used by the tracker (%s): %.0f MB", when, mb)
            except Exception as e:  # noqa: BLE001  (measuring shouldn't stop the tracker)
                self.log.info("  load: graphics memory read failed (%s)", e)
            finally:
                self.card_busy.release()
        threading.Thread(target=read, name="load log", daemon=True).start()
