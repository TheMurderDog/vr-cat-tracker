"""The app's bridge (cat_app/bridge.py) still finds every tracker function it listens in on.

The bridge replaces about 30 of the tracker's functions and methods by name (VRLink.place, CatTrack.update,
Health.cameras, anchor.Walk.step, run.tiles, ...) and reads a few of their attributes. A rename in the tracker
raises nothing at run time: the app just stops showing that value. This test fails instead:

1. install_hooks() runs against the real tracker modules (a pretend openvr), so a hooked name that is gone fails here;
2. each original takes the arguments the bridge's wrapper hands it;
3. the attributes the bridge reads off the tracker's objects are still set by those classes;
4. run.py still looks the replaced module-level functions up when it calls them, not through an earlier copy.

A stopgap: it shrinks each time the official tracker-to-app connection (review order step 28) removes a hook, and is
deleted when the last one goes. Run from engine/: python tests/test_bridge_hooks.py (no SteamVR, cameras or app)."""
import ast
import importlib
import inspect
import itertools
import sys
import types
from pathlib import Path

ENGINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ENGINE))


class _PretendOpenVR(types.ModuleType):
    """Any SteamVR constant the tracker reads at import time gets a made-up number."""
    _n = itertools.count(1000)

    def __getattr__(self, k):
        if k.startswith("__"):
            raise AttributeError(k)
        v = next(self._n)
        setattr(self, k, v)
        return v


class OverlayError(Exception):
    pass


_ovr = _PretendOpenVR("openvr")
_ovr.error_code = types.SimpleNamespace(OverlayError=OverlayError)
sys.modules["openvr"] = _ovr

# (module, name, positional arguments the bridge passes to the original, including self). None: the bridge passes
# on whatever the tracker passed (*a, **k), so only the name is checked; -2: these two first, then whatever came.
CALLS = [
    ("cat_tracker.vrlink", "VRLink.__init__", None),
    ("cat_tracker.vrlink", "VRLink.add_overlay", 4),       # self, name, image_path, width_m
    ("cat_tracker.vrlink", "VRLink.set_image", 3),         # self, name, image_path
    ("cat_tracker.vrlink", "VRLink.place", 4),             # self, name, T, alpha
    ("cat_tracker.vrlink", "VRLink.place_on_head", 4),     # self, name, T, alpha
    ("cat_tracker.vrlink", "VRLink.headset", None),
    ("cat_tracker.vrlink", "VRLink.quit_requested", 1),
    ("cat_tracker.vrlink", "VRLink.buzz_pattern", 5),      # self, hands, total_s, pulse_s, amplitude
    ("cat_tracker.vrlink", "VRLink.buzz", 3),              # self, seconds, strength (rising buzz, test buzz)
    ("cat_tracker.vrlink", "VRLink._refused", 3),          # self, what, error
    ("cat_tracker.locate", "CatTrack.update", 3),          # self, X, now
    ("cat_tracker.locate", "room_bounds", 2),              # rig, margin
    ("cat_tracker.alert", "Motion.update", 3),             # self, pos, now
    ("cat_tracker.alert", "Motion.kind", 3),               # self, now, oc
    ("cat_tracker.alert", "Proximity.__init__", -2),       # self, al, then whatever the tracker passes
    ("cat_tracker.alert", "Proximity.update", 4),          # self, dist, speed, now
    ("cat_tracker.alert", "Proximity.reset", 1),
    ("cat_tracker.feet", "Feet.positions", 3),             # self, vr, now
    ("cat_tracker.health", "Health.message", 2),           # self, now
    ("cat_tracker.health", "Health.cameras", 3),           # self, items, now
    ("cat_tracker.health", "Health.hint", 2),              # self, now
    ("cat_tracker.collect", "FrameSaver.__init__", None),
    ("cat_tracker.anchor", "load", None),
    ("cat_tracker.anchor", "AnchorCheck.__init__", None),
    ("cat_tracker.anchor", "AnchorCheck.step", None),
    ("cat_tracker.anchor", "Walk.__init__", None),
    ("cat_tracker.anchor", "Walk.step", None),
    ("cat_tracker.anchor", "Walk.stop", 1),
    ("cat_tracker.settings", "load", None),
    ("cat_tracker.run", "tiles", None),
    ("cat_tracker.run", "room_bounds", 2),
    ("tools.window", "quit_when_closed", None),
]

# attributes the bridge reads off the tracker's objects: (module, class, attributes its code must set on self)
ATTRS = [
    ("cat_tracker.vrlink", "VRLink", ["overlays", "ov", "input"]),
    ("cat_tracker.alert", "Motion", ["speed"]),
    ("cat_tracker.alert", "Proximity", ["radius", "underfoot"]),
    ("cat_tracker.feet", "Feet", ["serials", "tracked"]),
    ("cat_tracker.health", "Health", ["names"]),
    ("cat_tracker.collect", "FrameSaver", ["on", "n"]),
    ("cat_tracker.anchor", "AnchorCheck", ["off", "needs_reanchor", "reason"]),  # the last two through getattr
]

# module-level functions the bridge swaps on the module itself: run.py must call them through that module
SWAPPED = {"tiles": "run.tiles", "room_bounds": "run.room_bounds", "quit_when_closed": "tools.window"}


def lookup(mod, dotted):
    obj = importlib.import_module(mod)
    for part in dotted.split("."):
        obj = getattr(obj, part)
    return obj


def originals():
    """Every hooked function as the tracker defines it, before the bridge replaces it."""
    out = {}
    for mod, name, n in CALLS:
        try:
            out[(mod, name)] = (lookup(mod, name), n)
        except AttributeError:
            raise AssertionError(f"{mod}.{name} is gone, but cat_app/bridge.py hooks it") from None
    return out


def test_arguments(found):
    for (mod, name), (fn, n) in found.items():
        if n is None:
            continue
        sig = inspect.signature(fn)
        try:
            sig.bind(*([None] * n)) if n >= 0 else sig.bind_partial(*([None] * -n))
        except TypeError as e:
            raise AssertionError(f"{mod}.{name} no longer takes the {n} arguments the bridge passes: {e}") from None


def self_attrs(cls):
    """Names assigned as self.<name> anywhere in the class's own source, plus its properties and class attributes."""
    tree = ast.parse(inspect.getsource(cls))
    names = {k for k in dir(cls) if not k.startswith("__")}
    for node in ast.walk(tree):
        targets = []
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, (ast.AugAssign, ast.AnnAssign)):
            targets = [node.target]
        for t in targets:
            for sub in ast.walk(t):
                if isinstance(sub, ast.Attribute) and isinstance(sub.value, ast.Name) and sub.value.id == "self":
                    names.add(sub.attr)
    return names


def test_attributes():
    for mod, cls_name, wanted in ATTRS:
        cls = lookup(mod, cls_name)
        have = self_attrs(cls)
        missing = [a for a in wanted if a not in have]
        assert not missing, f"{mod}.{cls_name} no longer sets {missing}, which cat_app/bridge.py reads"


def test_run_looks_names_up():
    """run.py calls tiles, room_bounds and quit_when_closed by their module-level names, at call time."""
    src = (ENGINE / "cat_tracker" / "run.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in tree.body:  # a top-level `from tools.window import quit_when_closed` would bind it before the hook
        if isinstance(node, ast.ImportFrom) and node.module == "tools.window":
            assert all(a.name != "quit_when_closed" for a in node.names), \
                "run.py imports quit_when_closed at the top, so the bridge's replacement is never used"
    main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main")
    for node in ast.walk(main):  # a local of the same name in main() would hide the module's (hooked) one
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            for t in (node.targets if isinstance(node, ast.Assign) else [node.target]):
                for sub in ast.walk(t):
                    if isinstance(sub, ast.Name) and sub.id in ("tiles", "room_bounds"):
                        raise AssertionError(f"run.main assigns a local {sub.id}, so the bridge's hook is skipped")
    called = {n.func.id for n in ast.walk(main) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
    for name, where in SWAPPED.items():
        assert name in called, f"run.main no longer calls {name}; the bridge still hooks {where}"
    for name in ("settings.load", "anc.load"):
        mod_alias, fn = name.split(".")
        hit = any(isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == fn
                  and isinstance(n.func.value, ast.Name) and n.func.value.id == mod_alias for n in ast.walk(tree))
        assert hit, f"run.py no longer calls {name}(...); the bridge hooks it to read the settings / anchor"
    sets = {sub.attr for n in ast.walk(main) if isinstance(n, ast.Assign) for t in n.targets for sub in ast.walk(t)
            if isinstance(sub, ast.Attribute)}
    assert "measured_from" in sets, "run.main no longer sets Proximity.measured_from, which the app shows"


def test_install_hooks(found):
    from cat_app import bridge
    run_mod = bridge.install_hooks()  # a hooked name that is gone raises AttributeError here
    assert run_mod.__name__ == "cat_tracker.run"
    replaced = [f"{mod}.{name}" for (mod, name), (fn, _) in found.items() if lookup(mod, name) is not fn]
    kept = [f"{mod}.{name}" for (mod, name), (fn, _) in found.items() if lookup(mod, name) is fn]
    # VRLink.buzz, VRLink._refused and locate.room_bounds are called or read by the bridge, not replaced
    assert set(kept) == {"cat_tracker.vrlink.VRLink.buzz", "cat_tracker.vrlink.VRLink._refused",
                         "cat_tracker.locate.room_bounds"}, f"not replaced by install_hooks: {sorted(kept)}"
    assert len(replaced) == len(CALLS) - 3


def main():
    found = originals()
    test_arguments(found)
    test_attributes()
    test_run_looks_names_up()
    test_install_hooks(found)
    print(f"ok: the app's bridge finds all {len(CALLS)} tracker functions it uses, with the arguments it passes")


if __name__ == "__main__":
    main()
