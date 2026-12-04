"""Saves the moments the detector struggled with, for the next training round, while the tracker runs.

A moment is only saved when it is *sure* from other angles (two or more cameras confidently agree
on its position) and at least one camera that should see it didn't, or only weakly did. So nothing
is saved while it's out of the room, and every saved moment is one the model got partly wrong.
Each tracker run gets one session folder in my_data/captures (<date>-<time>-hard), made only once
the first moment is saved, in the same layout as 1_capture.bat, so 2_label.bat and 3_train.bat take it as is.
The boxes added for the cameras that missed its are marked in auto.json, so 2_label.bat shows them in
orange for you to check. A run stops saving after max_moments, or when the disk gets low.
"""

import json
import shutil
import time

from cat_tracker.collect import PictureWrites
from cat_tracker.locate import _foot, _inside, outline_box


class HardSaver:
    def __init__(self, root, names, hc, lc, log):
        self.root, self.names, self.log = root, names, log
        self._snap = None  # (module, detector) for the crop search, loaded on the first hard moment
        self.every = float(hc.get("every_s", 3.0))
        self.max_moments = int(hc.get("max_moments", 150))
        self.min_free = float(hc.get("min_free_gb", 10))
        self.min_strong = int(hc.get("min_sure_cameras", 2))
        self.radius = float(lc.get("outline_radius_m", 0.22))
        self.half_h = float(lc.get("outline_half_height_m", 0.15))
        self.floor_y = float(lc.get("floor_y_m", 0.0))
        self.dir = None
        self.n = 0
        self.last = -1e9
        self.on = True
        self.auto = {}
        self._writes = PictureWrites()

    def _crop(self, frame, guess):
        try:
            if self._snap is None:
                from cat_tracker import settings, snap
                self._snap = (snap, snap.make_detector(settings.load()))
            snap, det = self._snap
            return snap.crop_box(det, frame, guess)[0]
        except Exception as e:  # noqa: BLE001  (no crop search: no box, as when nothing's found)
            self.log.warning("Hard moments: no crop search (%s)", e)
            return None

    def _start(self):
        self.dir = self.root / (time.strftime("%Y%m%d-%H%M%S") + "-hard")
        (self.dir / "images").mkdir(parents=True, exist_ok=True)
        (self.dir / "labels").mkdir(parents=True, exist_ok=True)
        self.log.info("Saving moments the model struggled with to %s (at most %d)", self.dir, self.max_moments)
        (self.dir / "autolabel_method.json").write_text('{"method": "crop"}', encoding="utf-8")

    def __call__(self, items, strong_picked, final_picked, X, how_strong, rig, room, intrinsics, bounds, now):
        """strong_picked: the confident box used per camera (or None), from the first locate;
        final_picked: after weak boxes were added; X: its position this detection."""
        if not self.on or X is None or now - self.last < self.every:
            return
        self._writes.check()  # a picture from earlier that didn't save: stop here (run.py turns this off)
        if how_strong != "triangulated" or sum(b is not None for b in strong_picked) < self.min_strong:
            return  # not sure enough from the other angles to know it's really there
        h, w = items[0][0].shape[:2]
        rows_all, kinds = [], {}
        for c, it in enumerate(items):
            rows = []
            if it[2] == -1:  # unplugged: nothing to search or save there
                rows_all.append([])
                continue
            if strong_picked[c] is not None:
                rows.append(strong_picked[c])
            else:
                guess = outline_box(room["cameras"][c], intrinsics[c], X, self.radius, self.half_h, w, h)
                if guess is None:
                    rows_all.append([])
                    continue  # it's out of this camera's view: nothing missed
                if final_picked[c] is not None:
                    rows.append(final_picked[c])
                    kinds[c] = "unsure"
                else:
                    # the outline marks where to look; the model on an enlarged crop there finds its real box
                    # (cat_tracker.snap: the outline itself was right only 3% of the time). Nothing found: no box.
                    box = self._crop(it[0], guess)
                    if box is not None:
                        rows.append(box)
                        kinds[c] = "cross"
            rows_all.append([b for b in rows if _inside(_foot(rig, c, b, self.floor_y), bounds)])
        if not kinds:
            return  # every camera that could see it did, confidently
        if self.dir is None:
            self._start()
        if shutil.disk_usage(self.dir).free / 1e9 < self.min_free:
            self.on = False
            self.log.warning("Stopped saving hard moments: under %.0f GB free", self.min_free)
            return
        self.last = now
        for c, it in enumerate(items):
            if it[2] == -1:
                continue
            stem = f"{self.names[c]}_{self.n:06d}"
            # the label first: if it can't be written, no picture is left without one (read as "no cat")
            (self.dir / "labels" / f"{stem}.txt").write_text(
                "\n".join("0 %.6f %.6f %.6f %.6f" % ((b[0] + b[2]) / 2 / w, (b[1] + b[3]) / 2 / h,
                                                    (b[2] - b[0]) / w, (b[3] - b[1]) / h) for b in rows_all[c]),
                encoding="utf-8")
            self._writes.write(self.dir / "images" / f"{stem}.jpg", it[0].copy())
            if c in kinds:
                self.auto[stem] = kinds[c]
        (self.dir / "auto.json").write_text(json.dumps(self.auto, indent=0), encoding="utf-8")
        with open(self.dir / "moments.csv", "a", encoding="utf-8") as f:
            f.write(f"{self.n},{now:.3f}\n")
        self.n += 1
        if self.n >= self.max_moments:
            self.on = False
            self.log.info("Saved the most hard moments for one run (%d); stopping", self.n)

    def close(self):
        self._writes.close(self.log)
        if self.dir is not None:
            self.log.info("Saved %d hard moments (%d images) to %s", self.n, self.n * len(self.names), self.dir)
