"""Hard moments without a second cat model in the tracker (review step 23, lighter B7).
The tracker saves the moment with the boxes it has: confident ones, weak ones marked "unsure", and none for a
camera that missed it. It writes no autolabel_method.json, so 2_label.bat's autolabel runs the crop search there.
Run from engine/: python tests/test_hard_no_model.py"""
import json
import logging
import sys
import tempfile
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
try:
    import openvr  # noqa: F401
except ImportError:  # autolabel imports the calibration tools, which import SteamVR's module; unused here
    import types

    class _PretendOpenVR(types.ModuleType):
        def __getattr__(self, k):
            if k.startswith("__"):
                raise AttributeError(k)
            setattr(self, k, hash(k) % 10000)
            return getattr(self, k)
    sys.modules["openvr"] = _PretendOpenVR("openvr")
from cat_tracker import autolabel, hardframes, snap  # noqa: E402


def main():
    def no_second_model(*a, **k):
        raise AssertionError("the tracker loaded a second cat model")
    snap.make_detector = no_second_model
    hardframes.outline_box = lambda *a, **k: [100, 100, 160, 150]  # every camera should see it
    hardframes._foot = lambda rig, c, b, y: np.zeros(3)
    hardframes._inside = lambda X, bounds: True
    tmp = Path(tempfile.mkdtemp(prefix="hard_no_model_"))
    log = logging.getLogger("hard_test")
    hs = hardframes.HardSaver(tmp, ["n", "e", "s", "w"], {"every_s": 0, "min_free_gb": 0}, {}, log)
    frame = np.zeros((480, 640, 3), np.uint8)
    items = [(frame, 0.0, 1)] * 4
    strong = [np.array([10, 10, 60, 50, 0.9]), np.array([20, 20, 70, 60, 0.9]), None, None]
    weak = [strong[0], strong[1], np.array([30, 30, 80, 70, 0.2]), None]
    room = {"cameras": [None] * 4}
    X = np.array([0.0, 0.15, 0.0])

    hs(items, strong, strong, X, "triangulated", None, room, [None] * 4, None, 1.0)  # two missed, no weak box
    hs(items, strong, weak, X, "triangulated", None, room, [None] * 4, None, 2.0)    # one weak, one missed
    hs(items, strong[:2] + [np.array([1, 1, 5, 5, 0.9])] * 2, None, X, "triangulated", None, room, [None] * 4,
       None, 3.0)  # all four sure: not a hard moment
    hs.close()
    ses = hs.dir
    assert ses is not None and ses.name.endswith("-hard")
    assert hs.n == 2, hs.n
    rows = {p.stem: p.read_text(encoding="utf-8").split("\n") if p.read_text(encoding="utf-8") else []
            for p in (ses / "labels").glob("*.txt")}
    assert len(rows["n_000001"]) == 1 and len(rows["e_000001"]) == 1
    assert len(rows["s_000001"]) == 1 and rows["w_000001"] == [], rows
    assert rows["s_000000"] == [] and rows["w_000000"] == []
    assert json.loads((ses / "auto.json").read_text(encoding="utf-8")) == {"s_000001": "unsure"}
    assert not (ses / autolabel.METHOD_FILE).exists(), "autolabel must still run on it"
    assert len(list((ses / "images").glob("*.jpg"))) == 8
    assert autolabel.needs_run(ses, "00000000-000000"), "2_label.bat's autolabel runs on a new hard session"
    print("ok: hard moments are saved without a second model, and left for 2_label.bat's autolabel")


if __name__ == "__main__":
    main()
