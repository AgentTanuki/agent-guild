"""Local worker budget. Core tests use only the Node standard library."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import pytest

ROOT = Path(__file__).resolve().parents[3]
NODE = shutil.which("node")


@pytest.mark.skipif(not NODE or sys.platform == "win32", reason="POSIX Node runtime required")
def test_worker_get_controls():
    v = subprocess.check_output([NODE, "-p", "process.versions.node"], text=True)
    if tuple(map(int, v.strip().split(".")[:2])) < (22, 13):
        pytest.skip("node:sqlite needs Node 22.13+")
    path = Path(__file__).with_name("node_x402_get_guard_test.mjs")
    run = subprocess.run([NODE, str(path)], capture_output=True, text=True, timeout=50)
    assert run.returncode == 0, run.stderr or run.stdout
    assert json.loads(run.stdout) == dict(rejectedInputs=53, changed=35, workers=8, attempts=80,
                                           admitted=5, restartAdmitted=0, interruptedHeld=1)


@pytest.mark.skipif(not NODE or sys.platform == "win32", reason="POSIX Node runtime required")
def test_official_x402_worker_hook_when_installed():
    v = subprocess.check_output([NODE, "-p", "process.versions.node"], text=True)
    if tuple(map(int, v.strip().split(".")[:2])) < (22, 13):
        pytest.skip("node:sqlite needs Node 22.13+")
    verifiers = ROOT / "verifiers"
    installed = verifiers / "node_modules" / "@x402" / "core" / "package.json"
    if not installed.is_file():
        pytest.skip("install the existing verifiers lock to exercise @x402/core")
    pin = json.loads((verifiers / "package-lock.json").read_bytes())["packages"]["node_modules/@x402/core"]
    assert json.loads(installed.read_bytes())["version"] == pin["version"]
    script = verifiers / "verify_worker_budget.mjs"
    result = json.loads(subprocess.check_output([NODE, str(script)], timeout=20))
    assert result["payments"] == result["signatures"] == 0
    assert result["sameOrderCalls"] == 12 and result["admittedForSameOrder"] == 1
    assert result["rejectedBeforeOtherHooks"] == result["downstreamFailuresHeld"] == 3
