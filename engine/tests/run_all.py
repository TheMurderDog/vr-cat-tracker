"""Run every test in engine/tests, then the unused-names lint, and print one line for each.

Run from engine/:  ..\\.venv\\Scripts\\python.exe tests\\run_all.py
  --strict     a skipped test or a skipped lint counts as a failure (the GitHub check uses this)
  --no-lint    tests only
  NAME ...     only the tests whose file name contains NAME (e.g. "watchdog")

Each test runs as its own process from engine/ with CAT_TRACKER_TEST=1, one after the other. A test that stops
because PySide6 or openvr isn't installed is reported as skipped, not as passed. The exit code is 0 only when
nothing failed (and, with --strict, nothing was skipped)."""
import argparse
import importlib.util
import os
import re
import subprocess
import sys
import time
from pathlib import Path

TESTS = Path(__file__).resolve().parent
ENGINE = TESTS.parent
TIMEOUT_S = 600
# a missing optional package skips a test; anything else that goes wrong is a failure
OPTIONAL = ("PySide6", "openvr")
MISSING = re.compile(r"ModuleNotFoundError: No module named '([\w.]+)'")


def run_test(path):
    """Run one test file. Returns (result, seconds, detail) with result 'passed', 'skipped' or 'failed'."""
    env = dict(os.environ, CAT_TRACKER_TEST="1", PYTHONDONTWRITEBYTECODE="1")
    env.setdefault("QT_QPA_PLATFORM", "offscreen")  # the app's tests never open a window
    t0 = time.monotonic()
    try:
        p = subprocess.run([sys.executable, str(path)], cwd=ENGINE, env=env, capture_output=True, text=True,
                           timeout=TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return "failed", time.monotonic() - t0, f"still running after {TIMEOUT_S} s"
    secs = time.monotonic() - t0
    out = (p.stdout or "") + (p.stderr or "")
    if p.returncode == 0:
        last = [ln for ln in out.splitlines() if ln.strip()]
        return "passed", secs, last[-1].strip() if last else ""
    m = MISSING.search(out)
    if m and m.group(1).split(".")[0] in OPTIONAL:
        return "skipped", secs, f"needs {m.group(1).split('.')[0]}"
    return "failed", secs, out.strip()


def run_lint():
    """The unused-names lint (engine/ruff.toml). Returns (result, detail)."""
    if importlib.util.find_spec("ruff") is None:
        return "skipped", "ruff isn't installed (pip install ruff)"
    p = subprocess.run([sys.executable, "-m", "ruff", "check", "--no-cache", "--output-format", "concise", "."],
                       cwd=ENGINE, capture_output=True, text=True)
    out = ((p.stdout or "") + (p.stderr or "")).strip()
    return ("passed" if p.returncode == 0 else "failed"), out


def main(argv=None):
    ap = argparse.ArgumentParser(description="Run every test in engine/tests and the unused-names lint.")
    ap.add_argument("names", nargs="*", help="only tests whose file name contains one of these")
    ap.add_argument("--strict", action="store_true", help="a skipped test or lint counts as a failure")
    ap.add_argument("--no-lint", action="store_true", help="tests only")
    args = ap.parse_args(argv)

    files = sorted(TESTS.glob("test_*.py"))
    if args.names:
        files = [f for f in files if any(n in f.name for n in args.names)]
    if not files:
        print("No test files matched.")
        return 1
    counts = {"passed": 0, "skipped": 0, "failed": 0}
    failures = []
    for f in files:
        result, secs, detail = run_test(f)
        counts[result] += 1
        shown = detail if result != "failed" else "see below"
        print(f"{result:7}  {f.name:32} {secs:6.1f} s  {shown[:90]}", flush=True)
        if result == "failed":
            failures.append((f.name, detail))
    if not args.no_lint:
        result, detail = run_lint()
        counts[result] += 1
        print(f"{result:7}  {'lint (unused names)':32} {'':8}  {detail if result == 'skipped' else ''}", flush=True)
        if result == "failed":
            failures.append(("lint (unused names)", detail))

    for name, detail in failures:
        print(f"\n---- {name} ----\n{detail[-4000:]}")
    bad = counts["failed"] + (counts["skipped"] if args.strict else 0)
    print(f"\n{counts['passed']} passed, {counts['skipped']} skipped, {counts['failed']} failed"
          + (" (skips count as failures with --strict)" if args.strict and counts["skipped"] else ""))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
