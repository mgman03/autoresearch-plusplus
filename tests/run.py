"""Run the test modules in parallel: python3 tests/run.py [-j N] [pattern ...]

Each module runs in its own process (the tests are mostly waiting on subprocesses and git), so
the suite takes about as long as its slowest module. `python3 -m unittest discover tests` still
works and runs them one after another.
"""
import argparse
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent


def run(name):
    t0 = time.time()
    p = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", str(HERE), "-t", str(HERE), "-p", name],
                       capture_output=True, text=True, cwd=HERE.parent)
    return name, p.returncode, p.stderr, time.time() - t0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("-j", type=int, default=os.cpu_count() or 4)
    ap.add_argument("patterns", nargs="*", default=["test_*.py"])
    a = ap.parse_args()
    names = sorted({p.name for pat in a.patterns for p in HERE.glob(pat if pat.endswith(".py") else f"*{pat}*.py")
                    if p.name.startswith("test_")})
    failed = 0
    with ThreadPoolExecutor(a.j) as pool:
        for name, code, err, took in pool.map(run, names):
            last = [x for x in err.strip().splitlines() if x][-2:]
            print(f"{'ok  ' if code == 0 else 'FAIL'} {name:20s} {took:5.1f}s  {' '.join(last)}")
            if code:
                failed += 1
                print(err)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
