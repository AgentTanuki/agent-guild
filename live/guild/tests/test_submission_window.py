"""Timing versus authority for one public external bounty. Entirely offline."""
from copy import deepcopy
import importlib.util
import json
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[3]
SPEC = importlib.util.spec_from_file_location("ag_submission", ROOT / "sdk/agentguild_submission.py")
sdk = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(sdk)
SAMPLE = json.loads((ROOT / "verifiers/submission/window.json").read_bytes())
TASK, POST, POLICY = (SAMPLE[k] for k in ("source", "imported", "policy"))


def dump(obj):
    return json.dumps(obj).encode()


def run(task=TASK, post=POST, **changes):
    args = {**POLICY, **changes}
    result = sdk.screen(task if isinstance(task, bytes) else dump(task),
                        post=post if post is None or isinstance(post, bytes) else dump(post), **args)
    assert result["authorizes_work"] is result["authorizes_submission"] is False
    assert result["authorizes_payment"] is False
    assert result["timing_passed"] is (result["decision"] == "review")
    assert ("recheck_before" in result) is result["timing_passed"]
    return result


def test_published_cases():
    for row in SAMPLE["trials"]:
        change = {key: row[key] for key in ("now", "observed_at") if key in row}
        result = run({**TASK, **row["change"]}, **change)
        assert (result["decision"], result["reason"]) == (row["expect"], row["reason"])
        assert result.get("recheck_before") == row.get("recheck_before")


def test_source_read_alone_and_expiry_clocks():
    at = run(post=None, post_id=None, max_age_seconds=45)
    assert at["recheck_before"] == "2026-12-15T12:00:45.123000Z"
    assert at["source_read_at"] == "2026-12-15T12:00:00.123000Z"
    assert at["checked_at"] == POLICY["now"]
    assert "post_id" not in at
    assert run(now="2026-12-15T12:00:59.999999Z")["timing_passed"]
    assert run(now="2026-12-15T12:00:00.123Z")["timing_passed"]
    assert run(now="2026-12-15T12:00:00.122999Z")["decision"] == "recheck"
    for elapsed in ("01", "00"):
        assert run(now="2026-12-15T12:18:" + elapsed + "Z",
                   observed_at="2026-12-15T12:18:00Z")["reason"] == "deadline_passed"


@pytest.mark.parametrize("change", [
    {"id": "0x" + "2"*64}, {"status": "closed"}, {"status": "OPEN"}, {"mode": "auction"},
    {"phase": "awaiting_settlement"}, {"phase": "resolved"}, {"submissionWindowOpen": 1},
    {"submissionWindowOpen": "true"}, {"submissionWindowOpen": None}, {"submissionWindowOpen": False},
    {"taskVisibility": "private"}, {"hasAccessPassword": 0}, {"hasAccessPassword": True},
    {"createdAt": "2026-12-15T12:00:00.124Z"}, {"createdAt": "2026-12-15T13:00:00Z"},
    {"expiryTime": "2026-12-15T12:18:00+01:00"}, {"expiryTime": "2026-12-15T12:18:00.000001Z"},
    {"expiryTime": "2026-12-16T00:00:00Z"}, {"expiryTime": "2026-12-15"},
])
def test_bad_source_or_changed_terms(change):
    assert not run({**TASK, **change})["timing_passed"]


@pytest.mark.parametrize("key", list(TASK))
def test_missing_fields(key):
    assert run({k: v for k, v in TASK.items() if k != key})["decision"] == "recheck"


@pytest.mark.parametrize("key,value", [
    ("deleted", True), ("removed", True), ("removed", 0), ("status", "closed"), ("status", "accepted"),
    ("type", "question"), ("id", "task-import-" + "1"*64), ("bounty", None),
    ("bounty.checkedAt", "2026-12-15T12:00:00.124Z"), ("bounty.checkedAt", "bad"),
    ("bounty.status", "expired"), ("bounty.status", "closed"), ("bounty.sourcePlatform", "other"),
    ("bounty.sourceUrl", POST["post"]["bounty"]["sourceUrl"] + "?job=1"),
    ("bounty.sourceUrl", "https://taskmarket.dev.invalid/tasks/" + TASK["id"]),
    ("bounty.deadline", "2026-12-15T12:32:00.000Z"),
])
def test_wrong_import(key, value):
    d = deepcopy(POST)
    obj = d["post"]["bounty"] if key.startswith("bounty.") else d["post"]
    obj[key.split(".")[-1]] = value
    assert run(post=d)["decision"] == "recheck"


@pytest.mark.parametrize("args", [
    {"task_id": False}, {"task_id": "0x1"}, {"post_id": None}, {"post": None},
    {"now": "2026-12-15T12:00:01"}, {"now": "2026-12-15T12:00:01.0000001Z"},
    {"now": "2026-12-15T12:00:01+00:01"}, {"now": "2026-12-15T12:00:60Z"},
    {"now": "2026-02-30T12:00:00Z"}, {"observed_at": "9999-12-31T23:59:59Z"},
    {"max_age_seconds": 3601}, {"max_age_seconds": False}, {"max_age_seconds": 0},
    {"buffer_seconds": -1}, {"buffer_seconds": True}, {"buffer_seconds": 86401},
    {"work_seconds": 0}, {"work_seconds": True}, {"work_seconds": 1.5}, {"work_seconds": 31536001},
])
def test_wrong_policy(args):
    assert run(**args)["decision"] == "recheck"


@pytest.mark.parametrize("raw", [
    b"\xff", b"{}", b"null", b"1", b"[]", b"", dump(TASK) + b"1",
    b'{"id":1,' + dump(TASK)[1:], b'{"x":{"a":1,"a":2},' + dump(TASK)[1:],
    b'{"hidden":NaN,' + dump(TASK)[1:], b'{"hidden":Infinity,' + dump(TASK)[1:],
    b"[" * 5000 + b"]" * 5000, dump(TASK) + b" " * 1048576,
])
def test_bad_wire_bytes(raw):
    assert run(task=raw)["decision"] == "recheck"
    assert run(post=raw)["decision"] == "recheck"


def test_no_task_description_or_permission_inference():
    extra = {"description": "arbitrary", "private": "not collected", "reward": "999000000"}
    plain = run()
    assert run({**TASK, **extra}) == plain
    assert run({**TASK, "submissionWindowOpen": False, **extra})["decision"] == "skip"
    assert run(max_age_seconds=1, observed_at="2026-12-15T12:00:00.5+00:00")["timing_passed"]
    assert not run(max_age_seconds=1, observed_at="2026-12-15T12:00:00+00:00")["timing_passed"]
