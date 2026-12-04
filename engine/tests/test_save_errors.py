"""A picture or label that can't be saved stops that saving, not the tracker (review step 8, stability 16).
Here: the picture writes report a failed write on the next check, and the savers pass it up (run.py then turns
that saving off; tests/test_run_transcript.py capture_save_fails covers that part). A label is written before its
picture, so a failed label leaves no picture without one. Run from engine/: python tests/test_save_errors.py"""
import logging
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from cat_tracker.collect import FrameSaver, PictureWrites  # noqa: E402
from cat_tracker.hardframes import HardSaver  # noqa: E402


class Log(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines = []

    def emit(self, r):
        self.lines.append(r.getMessage())


def settle(w):
    for _ in range(200):
        if all(f.done() for _, f in w.pending):
            return
        time.sleep(0.01)


def main():
    tmp = Path(tempfile.mkdtemp(prefix="save_errors_"))
    log = logging.getLogger("save_errors_test")
    h = Log()
    log.addHandler(h)
    log.propagate = False
    frame = np.zeros((48, 64, 3), np.uint8)

    w = PictureWrites()
    w.write(tmp / "fine.jpg", frame)
    settle(w)
    w.check()  # a write that worked: nothing to say
    assert (tmp / "fine.jpg").is_file() and not w.pending
    w.write(tmp / "no such folder" / "lost.jpg", frame)  # cv2.imwrite returns False (or raises) here
    settle(w)
    try:
        w.check()
        raise AssertionError("a failed picture write wasn't reported")
    except OSError as e:
        assert "lost.jpg" in str(e), e
    w.close(log)  # at the end it's only logged
    assert any("lost.jpg" in x for x in h.lines), h.lines

    # FrameSaver: the next call after a failed write raises, so run.py can stop capturing
    s = FrameSaver(tmp / "captures", ["a"], every_s=0.0, min_free_gb=0.0, log=log)
    s._writes.write(tmp / "no such folder" / "gone.jpg", frame)
    settle(s._writes)
    try:
        s([(frame, 0.0, 1)], [np.zeros((0, 5))], None, {}, None, 1.0)
        raise AssertionError("FrameSaver carried on after a failed picture write")
    except OSError:
        pass
    # a label that can't be written: no picture is left without one
    s2 = FrameSaver(tmp / "captures2", ["a"], every_s=0.0, min_free_gb=0.0, log=log)
    (s2.dir / "labels").rmdir()
    try:
        s2([(frame, 0.0, 1)], [np.zeros((0, 5))], None, {}, None, 1.0)
        raise AssertionError("a label write into a missing folder didn't fail")
    except OSError:
        pass
    s2.close()
    assert not list((s2.dir / "images").iterdir()), "a picture was saved without its label"
    s.close()

    # HardSaver: the same check before saving more
    hs = HardSaver(tmp / "captures", ["a"], {}, {}, log)
    hs._writes.write(tmp / "no such folder" / "hard.jpg", frame)
    settle(hs._writes)
    try:
        hs([(frame, 0.0, 1)], [None], [None], np.zeros(3), "triangulated", None, None, None, None, 1.0)
        raise AssertionError("HardSaver carried on after a failed picture write")
    except OSError:
        pass
    hs.close()
    print("ok: a failed save is reported to the tracker, and no picture is left without its label")


if __name__ == "__main__":
    main()
