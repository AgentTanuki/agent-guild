"""Reproduce the frozen plan, verify the timestamp and exercise the buyer's UTC policy."""
from base64 import urlsafe_b64decode
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import importlib.util
import json
from pathlib import Path
import random
import subprocess
import sys

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
import pytest


ROOT = Path(__file__).resolve().parents[3]
DATA = ROOT / "verifiers/delivery/terms"
spec = importlib.util.spec_from_file_location("terms", DATA / "replay.py")
reader = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reader)
age = reader.age
REF = "2026-11-15T00:00:00.000Z"
DEFAULT = dict(source="declared_coverage", reference_time=REF, max_age_seconds=86400, as_of=REF)


def load(name):
    return json.loads((DATA / name).read_bytes())


def assess(**kw):
    return age.assess(**{**DEFAULT, **kw})


def test_frozen_inputs_and_signed_plan_receipt():
    run = load("run.json")
    for name, expected in run["sha256"].items():
        path = (DATA / name).resolve()
        assert path.parent == DATA or path == ROOT / "sdk/agentguild_freshness.py"
        assert sha256(path.read_bytes()).hexdigest() == expected
    stamp = load("plan-receipt.json")
    assert stamp["hash"] == run["sha256"]["plan.json"] == reader.PLAN
    key = urlsafe_b64decode(stamp["public_key"] + "==")
    assert sha256(key).hexdigest() == stamp["key_id"] == (
        "be1b4ee432dc9e21dcc367a6be4a5c0fb55cf1535663b5a5489dcd8cc56d4e22")
    assert stamp["service_id"] == "swarmmemo.com" and stamp["seq"] == 5821
    assert stamp["schema"] == "swarmmemo-notary/1"
    Ed25519PublicKey.from_public_bytes(key).verify(
        urlsafe_b64decode(stamp["signature"] + "=="), stamp["payload"].encode())
    assert json.loads(stamp["payload"]) == {k: stamp[k] for k in
        ("schema", "service_id", "hash", "time", "seq", "key_id")}
    assert datetime.fromtimestamp(stamp["time"], timezone.utc).isoformat() == run["plan_digest_utc"]
    assert run["plan_digest_utc"] < run["first_fixture_read"] <= run["last_fixture_read"] < run["observation"]["utc"]
    assert run["npm_executions"] == 0 and run["spend_usdc"] == "0"


def test_raw_result_matches_the_plan():
    result = load("observations.json")
    plan = load("plan.json")
    rows = result["cases"]
    assert result["manifest_sha256"] == plan["manifest_sha256"]
    assert [[r[k] for k in plan["columns"]] for r in rows] == plan["predictions"]
    assert len(rows) == len(load("run.json")["verdicts"]) == 7
    assert all(r["result_bytes"] == r["commitment"] and not r["receipt_binds_terms"]
               and not r["capture_history_verified"] and r["settlement_event"] == "unassessed" for r in rows)
    assert dict(rows[0], case=rows[-1]["case"], criterion="fail") == rows[-1]
    assert [r["supplied_terms"] for r in rows[3:6]] == ["mismatch", "absent", "match"]
    assert all(r["frozen_terms"] == "mismatch" for r in rows[3:6])
    assert not result["authorizes_payment"] and not result["authorizes_replay"]
    for k, role in (("offer", "declared_coverage"), ("result", "result_as_of")):
        actual = assess(as_of="2026-11-01T00:00:00.000Z", source=role)
        assert actual == result["buyer_rule_07"][k]
        assert actual["age_us"] == "1209600000000" and actual["comparison"] == "too_old"


def test_local_loader_rejects_corruption_and_symbolic_links(tmp_path):
    item = tmp_path / "manifest.json"
    item.write_bytes(b"{}")
    digest = sha256(b"{}").hexdigest()
    assert reader.pinned(item, digest, 2) == b"{}"
    with pytest.raises(ValueError):
        reader.pinned(item, digest, 3)
    with pytest.raises(ValueError):
        reader.pinned(item, "0" * 64)
    other = tmp_path / "other"
    other.symlink_to(item)
    with pytest.raises(ValueError):
        reader.pinned(other, digest)
    with pytest.raises(ValueError):
        reader.run(tmp_path)


@pytest.mark.parametrize("stamp,expected", [
    (None, "missing"), ("", "invalid"), ("2026-11-14", "invalid"),
    ("2026-11-14T11:00:00", "invalid"), ("2026-02-29T11:00:00Z", "invalid"),
    ("2026-11-14T00:00:00.0000001Z", "invalid"), (True, "invalid"), (0, "invalid"),
    ("2026-11-14T00:00:00-00:00", "invalid"), ("2026-11-14T01:00:00+01:00", "invalid"),
    ("2026-11-15T00:00:00.000001Z", "future"), ("2026-11-14T00:00:00+00:00", "within_limit"),
    ("2026-11-13T23:59:59.999999Z", "too_old"), (REF, "within_limit"),
    ("2026-11-13T23:59:60Z", "invalid"), ("2026-11-14T00:00:00Z\n", "invalid"),
])
def test_policy_on_all_sources(stamp, expected):
    for source in age.SOURCES:
        result = assess(as_of=stamp, source=source)
        assert result["comparison"] == expected
        assert result["all_records_fresh"] is None and result["task_accepted"] is None
        assert not result["timestamp_verified"] and not result["authorizes_payment"]
        assert not result["authorizes_replay"]
        if expected == "within_limit":
            assert result["next"] == "check_other_requirements"
        elif source != "result_as_of" and expected == "too_old":
            assert result["next"] == "skip_if_required"
        else:
            assert result["next"] == "hold"


@pytest.mark.parametrize("kw", [
    {"source": "seller_permission"}, {"reference_time": None}, {"reference_time": "now"},
    {"max_age_seconds": True}, {"max_age_seconds": 1.0}, {"max_age_seconds": -1},
    {"max_age_seconds": "900"}, {"max_age_seconds": 2**53},
])
def test_unusable_policy(kw):
    with pytest.raises(ValueError):
        assess(**kw)


def test_fixed_point_comparisons():
    rng = random.Random(3805)
    ref = datetime.fromisoformat(REF.replace("Z", "+00:00"))
    for _ in range(400):
        maximum = rng.randrange(0, 100_000)
        us = rng.choice((0, maximum * 1_000_000, rng.randrange(-1_000_000, 100_000_000_000))) + rng.randrange(-2, 3)
        d = (ref - timedelta(microseconds=us)).isoformat()
        out = assess(as_of=d, max_age_seconds=maximum)
        assert out["age_us"] == str(us)
        assert (out["comparison"] == "within_limit") == (0 <= us <= maximum * 1_000_000)


def test_declared_time_cannot_decide_the_result():
    recent = "2026-11-14T23:00:00Z"
    old = "2026-11-10T23:00:00Z"
    assert assess(as_of=recent)["comparison"] == "within_limit"
    assert assess(as_of=old, source="result_as_of")["comparison"] == "too_old"
    assert assess(as_of=old)["comparison"] == "too_old"
    assert assess(as_of=recent, source="result_as_of")["comparison"] == "within_limit"
    assert assess(as_of=None, source="newest_evidence")["next"] == "hold"


def test_stdin_only_one_field_set_and_no_echo():
    raw = json.dumps(DEFAULT).encode()
    command = [sys.executable, str(ROOT / "sdk/agentguild_freshness.py")]
    passed = subprocess.run(command, input=raw, capture_output=True, check=True)
    assert json.loads(passed.stdout) == assess()
    for item in (b"{}" + b" " * 1023, b"\xff", b"null", b"[]", b"NaN",
                 b'{"source":"newest_evidence",' + raw[1:],
                 b'{"extra":"sensitive",' + raw[1:]):
        with pytest.raises(ValueError):
            age._parse(item)
    invalid = subprocess.run(command, input=b'{"extra":"sensitive"}', capture_output=True)
    assert invalid.returncode == 2 and not invalid.stdout and b"sensitive" not in invalid.stderr
