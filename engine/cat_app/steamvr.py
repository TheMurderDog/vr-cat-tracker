"""The app's small connection to SteamVR, now that it has no window in VR.

It draws nothing in VR (the tracker itself shows the cat there). It is only for:
- assigning the foot trackers by waving them (cat_app.feet_pick reads the trackers' positions through it), and
- closing the app together with SteamVR when SteamVR started it (--background, see cat_app.autostart).

It connects as a background app, so it doesn't start SteamVR by itself: while SteamVR isn't running it tries again
every 5 seconds, and it reconnects if SteamVR is restarted.
"""

from PySide6.QtCore import QCoreApplication, QObject, QTimer


class SteamVrLink(QObject):
    def __init__(self, log, parent=None, quit_with_steamvr=False):
        super().__init__(parent)
        self.log = log
        self.quit_with_steamvr = quit_with_steamvr
        self.openvr = None
        self.vr = None
        self.connect_timer = QTimer(self, interval=5000, timeout=self.try_connect)
        self.pump = QTimer(self, interval=250, timeout=self.tick)
        try:
            import openvr
        except ImportError as e:
            self.log(f"openvr isn't installed ({e}): assigning foot trackers won't work")
            return
        self.openvr = openvr
        self.try_connect()
        self.connect_timer.start()

    def source(self):
        """(openvr module, IVRSystem) while connected, else None (what cat_app.feet_pick asks for)."""
        return (self.openvr, self.vr) if self.vr is not None else None

    def try_connect(self):
        if self.vr is not None or self.openvr is None:
            return
        ovr = self.openvr
        try:
            if not ovr.isRuntimeInstalled() or not ovr.isHmdPresent():
                return
            self.vr = ovr.init(ovr.VRApplication_Background)
        except Exception:  # noqa: BLE001 - SteamVR not running yet: try again later
            self.vr = None
            return
        self.pump.start()
        self.log("Connected to SteamVR")

    def tick(self):
        ovr = self.openvr
        ev = ovr.VREvent_t()
        try:
            while self.vr.pollNextEvent(ev):
                if ev.eventType == ovr.VREvent_Quit:
                    try:
                        self.vr.acknowledgeQuit_Exiting()
                    except Exception:  # noqa: BLE001
                        pass
                    self.disconnect()
                    if self.quit_with_steamvr:
                        self.log("SteamVR is closing: closing too")
                        QCoreApplication.quit()
                    else:
                        self.log("SteamVR is closing")
                    return
        except Exception as e:  # noqa: BLE001
            self.log(f"Lost SteamVR ({type(e).__name__}); trying to reconnect")
            self.disconnect()

    def disconnect(self):
        self.pump.stop()
        if self.vr is not None:
            try:
                self.openvr.shutdown()
            except Exception:  # noqa: BLE001
                pass
        self.vr = None

    def close(self):
        self.connect_timer.stop()
        self.disconnect()
