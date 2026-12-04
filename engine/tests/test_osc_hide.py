"""VRChat: the avatar's cat is sent as hidden when the tracker's loop is stuck or the tracker stops (review step
10, stability 9). VRChat keeps the last values it got, so otherwise the cat would stay at its last spot.
Fake sockets; no VRChat or SteamVR needed. Run from engine/: python tests/test_osc_hide.py"""
import sys
import time
import types
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
try:
    import openvr  # noqa: F401
except ImportError:  # run.py imports SteamVR's module; any name will do for what's used here
    class _PretendOpenVR(types.ModuleType):
        def __getattr__(self, k):
            if k.startswith("__"):
                raise AttributeError(k)
            setattr(self, k, hash(k) % 10000)
            return getattr(self, k)
    sys.modules["openvr"] = _PretendOpenVR("openvr")
from cat_tracker import osc  # noqa: E402


class FakeSock:
    def __init__(self):
        self.sent = []

    def sendto(self, data, addr):
        self.sent.append((data, addr))

    def close(self):
        pass


def last_bool(sent, name):
    for data, _ in reversed(sent):
        if data.startswith(("/avatar/parameters/" + name + "\0").encode()):
            return data.endswith(b",T\0\0")
    return None


class FakeVR:
    def headset(self):
        T = np.eye(4)
        T[:3, 3] = [0.0, 1.6, 0.0]
        return T


def wait_for(cond, s=2.0):
    end = time.monotonic() + s
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


def main():
    # the stream: visible while the loop hands positions over, hidden once it stops for hide_after_s
    cat = osc.OscCat({})
    cat.sock = FakeSock()
    s = osc.OscStream(cat, FakeVR(), 200, hide_after_s=0.3)
    try:
        time.sleep(0.05)
        assert last_bool(cat.sock.sent, "CatVisible") is False, "nothing handed over yet: hidden"
        stop = [False]

        def loop():  # the main loop, handing over the cat close by, 100 times a second
            while not stop[0]:
                s.set_cat([0.5, 0.15, -1.0], True, "normal", True, np.eye(4))
                time.sleep(0.01)
        import threading
        th = threading.Thread(target=loop, daemon=True)
        th.start()
        assert wait_for(lambda: last_bool(cat.sock.sent, "CatVisible") is True), "seen: visible"
        assert last_bool(cat.sock.sent, "CatNear") is True
        stop[0] = True  # the loop gets stuck
        th.join()
        time.sleep(0.15)
        assert last_bool(cat.sock.sent, "CatVisible") is True, "a short wait isn't hidden"
        assert wait_for(lambda: last_bool(cat.sock.sent, "CatVisible") is False), "stuck: hidden"
        assert last_bool(cat.sock.sent, "CatNear") is False
        s.set_cat([0.5, 0.15, -1.0], True, "normal", False, np.eye(4))  # it goes round again
        assert wait_for(lambda: last_bool(cat.sock.sent, "CatVisible") is True), "back: visible again"
    finally:
        s.stop()

    # the watchdog's messages, and its sender
    msgs = osc.hide_messages("/p/")
    assert msgs == [osc.message("/p/CatVisible", False), osc.message("/p/CatNear", False)]
    from cat_tracker import watchdog
    log = types.SimpleNamespace(info=lambda *a: None)
    h = watchdog.OscHide("127.0.0.1", 9000, "/avatar/parameters/", log)
    h.sock = FakeSock()
    h.send()
    assert [a for _, a in h.sock.sent] == [("127.0.0.1", 9000)] * 2
    assert last_bool(h.sock.sent, "CatVisible") is False and last_bool(h.sock.sent, "CatNear") is False

    # run.py passes VRChat's address to the watchdog only when it sends to VRChat
    from cat_tracker import run
    cmds = []
    real = run.subprocess.Popen
    run.subprocess.Popen = lambda cmd, **k: cmds.append(cmd)
    try:
        quiet = types.SimpleNamespace(info=lambda *a: None, warning=lambda *a: None)
        run.start_watchdog(3.0, True, quiet)
        run.start_watchdog(3.0, True, quiet, osc.OscCat({"port": 9001}))
    finally:
        run.subprocess.Popen = real
    assert "--osc-host" not in cmds[0]
    i = cmds[1].index("--osc-host")
    assert cmds[1][i:i + 6] == ["--osc-host", "127.0.0.1", "--osc-port", "9001", "--osc-prefix", "/avatar/parameters/"]
    print("ok: the avatar's cat is sent as hidden while the tracker's loop is stuck, and by the watchdog")


if __name__ == "__main__":
    main()
