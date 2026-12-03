"""The app's small SteamVR connection (cat_app.steamvr): connects as a background app, hands foot-tracker access to
cat_app.feet_pick, and closes the app with SteamVR only when SteamVR started it.
Run from engine/: python tests/test_steamvr_link.py (no SteamVR needed: a pretend openvr)."""
import os
import sys
import types
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


class FakeVr:
    def __init__(self, events):
        self.events = list(events)
        self.acked = False

    def pollNextEvent(self, ev):
        if not self.events:
            return False
        ev.eventType = self.events.pop(0)
        return True

    def acknowledgeQuit_Exiting(self):
        self.acked = True


def fake_openvr(running=True, events=()):
    m = types.ModuleType("openvr")
    m.VRApplication_Background = 3
    m.VREvent_Quit = 700
    m.inits, m.shutdowns = [], 0
    m.system = FakeVr(events)

    def init(kind):
        if not m.running:
            raise RuntimeError("SteamVR isn't running")
        m.inits.append(kind)
        return m.system

    def shutdown():
        m.shutdowns += 1
    m.running = running
    m.isRuntimeInstalled = lambda: True
    m.isHmdPresent = lambda: m.running
    m.init, m.shutdown = init, shutdown
    m.VREvent_t = lambda: types.SimpleNamespace(eventType=0)
    return m


def make(ovr, quit_with_steamvr):
    sys.modules["openvr"] = ovr
    from PySide6.QtCore import QCoreApplication
    app = QCoreApplication.instance() or QCoreApplication([])
    from cat_app.steamvr import SteamVrLink
    lines = []
    quits = []
    app.quit = lambda: quits.append(1)  # noqa: E731 - only counted, the test keeps running
    QCoreApplication.quit = staticmethod(lambda: quits.append(1))
    return SteamVrLink(lines.append, quit_with_steamvr=quit_with_steamvr), lines, quits


def test_not_running_then_connects():
    ovr = fake_openvr(running=False)
    link, lines, _ = make(ovr, False)
    assert link.source() is None and not ovr.inits
    ovr.running = True
    link.try_connect()
    assert ovr.inits == [ovr.VRApplication_Background], "connects as a background app (doesn't start SteamVR)"
    assert link.source() == (ovr, ovr.system)
    assert "Connected to SteamVR" in lines
    link.close()


def test_quit_closes_app_only_when_started_by_steamvr():
    for started_by_steamvr in (True, False):
        ovr = fake_openvr(events=[1, 700])
        link, lines, quits = make(ovr, started_by_steamvr)
        link.tick()
        assert ovr.system.acked and ovr.shutdowns == 1 and link.source() is None
        assert bool(quits) == started_by_steamvr, (started_by_steamvr, quits)
        link.close()


def test_no_openvr():
    sys.modules["openvr"] = None  # import fails
    from cat_app.steamvr import SteamVrLink
    lines = []
    link = SteamVrLink(lines.append)
    assert link.source() is None and "openvr isn't installed" in lines[0]
    link.close()


if __name__ == "__main__":
    test_not_running_then_connects()
    test_quit_closes_app_only_when_started_by_steamvr()
    test_no_openvr()
    print("ok")
