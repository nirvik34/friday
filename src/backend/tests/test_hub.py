"""
Runs each hub check script in its own process: every script configures its own
environment (secrets, temp databases) before importing main, so they can't share one.
Run: cd src/backend && python -m pytest tests
"""
import pathlib
import subprocess
import sys

import pytest

HERE = pathlib.Path(__file__).parent
BACKEND = HERE.parent
CHECKS = sorted(p.name for p in HERE.glob("check_*.py"))


@pytest.mark.parametrize("script", CHECKS)
def test_check_script(script):
    r = subprocess.run([sys.executable, str(HERE / script), str(BACKEND)],
                       capture_output=True, text=True, timeout=120)
    passes = [l for l in r.stdout.splitlines() if l.startswith("PASS")]
    assert r.returncode == 0, f"{script} failed:\n{r.stdout[-3000:]}\n{r.stderr[-3000:]}"
    assert passes, f"{script} reported no passing checks"
