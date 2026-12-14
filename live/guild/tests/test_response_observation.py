"""Offline tests for passive capture. No client or live orders."""
import gzip
from hashlib import sha256
import importlib.util
import json
from pathlib import Path
import random

import pytest


ROOT = Path(__file__).resolve().parents[3]
DATA = ROOT / "verifiers" / "delivery" / "observation"
AT = "2026-12-14T15:20:01.092381Z"
BEFORE = "before_content_decoding"
AFTER = "after_content_decoding"
OPTS = dict(buyers=[88], chain="eip155:137", end="2026-12-15T00:00:00Z", days=7)


def load(module):
    spec = importlib.util.spec_from_file_location(module, ROOT / "sdk" / (module + ".py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


Observation = load("agentguild_observation").Observation
count = load("agentguild_coverage").count


def recorder(**args):
    return Observation(**{**dict(phase="paid_response", status=202, scope=AFTER, at=AT), **args})


def seen(body, **args):
    rec = recorder(**args)
    rec.update(body)
    rec.finish(transport_complete=True)
    return rec


def settled(response):
    return {"chain": OPTS["chain"], "tx": 2, "payer": 1, "recipient": 4, "endpoint": 1,
            "settled": "2026-12-14T15:20:01Z", "role": "monitor", "http": response}


def test_published_sample():
    data = json.loads((DATA / "sample.json").read_bytes())
    assert data["synthetic"] is True
    actual = []
    for case in data["observations"]:
        r = Observation(**case["begin"])
        for fragment in case["fragments"]:
            r.update(fragment.encode("utf-8"))
        result = r.finish(transport_complete=case["transport_complete"])
        actual.append(result)
        assert not any(result[k] for k in (
            "authorizes_payment", "authorizes_replay", "verifies_delivery", "verifies_settlement"))
    assert actual == json.loads((DATA / "expected.json").read_bytes())


@pytest.mark.parametrize("status", [200, 201, 202, 204, 206, 301, 400, 402, 410, 500, 599])
def test_status_is_just_an_observation(status):
    r = seen(b"", status=status, expected_bytes=0).record()
    assert r["http"] == dict(sha256=sha256(b"").hexdigest(), at=AT, bytes=0, scope=AFTER, status=status)
    assert r["reason"] is None and r["verifies_delivery"] is False


def test_different_byte_domains_and_trailing_newline():
    b = b'{"data": "private-payload-string"}\r\n'
    compressed = gzip.compress(b, mtime=0)
    decoded = seen(gzip.decompress(compressed)).record()
    encoded = seen(compressed, scope=BEFORE, expected_bytes=len(compressed)).record()
    trimmed = seen(b.strip()).record()
    assert len({r["http"]["sha256"] for r in (encoded, decoded, trimmed)}) == 3
    assert decoded["http"]["sha256"] == sha256(b).hexdigest()
    assert b"private-payload-string" not in json.dumps(decoded).encode()
    assert encoded["http"]["scope"] == BEFORE and decoded["http"]["scope"] == AFTER
    wrong = seen(b, expected_bytes=len(compressed)).record()
    assert wrong["reason"] == "length_mismatch" and wrong["http"]["sha256"] is None


def test_chunks_do_not_change_digest():
    randomizer = random.Random(71715)
    for _ in range(100):
        payload = randomizer.randbytes(randomizer.randint(0, 25000))
        rec = recorder(expected_bytes=len(payload))
        pos = 0
        rec.update(b"")
        while pos < len(payload):
            size = randomizer.randint(1, 5000)
            rec.update(payload[pos:pos+size])
            pos += size
        assert rec.finish(transport_complete=True) == seen(payload).record()


@pytest.mark.parametrize("complete,length,budget,reason", [
    (True, 2, 9, "length_mismatch"), (True, 8, 9, "length_mismatch"),
    (False, 4, 9, "interrupted"), (False, None, 9, "interrupted"),
    (True, 4, 3, "hash_budget"), (True, None, 3, "hash_budget"),
])
def test_no_prefix_digest(complete, length, budget, reason):
    r = recorder(expected_bytes=length, budget=budget)
    r.update(b"ab")
    r.update(b"cd")
    result = r.finish(transport_complete=complete)
    assert result["reason"] == reason
    part = r.coverage_http(paid_exchange_verified=True)
    assert part["scope"] == "incomplete" and part["bytes"] == 4 and part["sha256"] is None
    counts = count([settled(part)], **OPTS)
    assert counts["partition"]["incomplete_body"] == 1 and counts["partition"]["full_digest"] == 0


def test_no_new_settlement_on_readback_or_challenge():
    a = seen(b"authorization required", status=402, phase="unpaid")
    b = seen(b"later", status=200, phase="lookup")
    c = seen(b"queued")
    for r in a, b:
        with pytest.raises(ValueError):
            r.coverage_http(paid_exchange_verified=True)
    for choice in False, 1, None, "yes":
        with pytest.raises(ValueError):
            c.coverage_http(paid_exchange_verified=choice)
    row = settled(c.coverage_http(paid_exchange_verified=True))
    stats = count([row], **OPTS)
    assert stats["statuses_with_full_digest"] == {"202": 1}
    assert stats["verifies_delivery"] is stats["authorizes_payment"] is False
    with pytest.raises(ValueError):
        count([row, row], **OPTS)
    assert count([settled(None)], **OPTS)["partition"]["no_http"] == 1


def test_invalid_chunk_poisoned_and_contents_never_returned():
    rec = recorder()
    rec.update(b"hi")
    with pytest.raises(ValueError, match="^invalid observation$"):
        rec.update("do-not-log")
    rec.update(b"more")
    end = rec.finish(transport_complete=True)
    assert end["reason"] == "invalid_bytes" and end["http"]["bytes"] is end["http"]["sha256"] is None
    assert "do-not-log" not in json.dumps(end)


def test_final_means_final_and_readback_is_a_copy():
    rec = recorder()
    with pytest.raises(ValueError):
        rec.record()
    with pytest.raises(ValueError):
        rec.coverage_http(paid_exchange_verified=True)
    rec.update(b"123")
    result = rec.finish(transport_complete=True)
    result["http"]["status"] = 201
    rec.coverage_http(paid_exchange_verified=True)["bytes"] = 5
    assert rec.record()["http"]["status"] == 202 and rec.record()["http"]["bytes"] == 3
    with pytest.raises(ValueError):
        rec.update(b"123")
    with pytest.raises(ValueError):
        rec.finish(transport_complete=True)


@pytest.mark.parametrize("flag", [0, 1, "false", None, []])
def test_invalid_completion_cannot_be_promoted(flag):
    rec = recorder()
    with pytest.raises(ValueError):
        rec.finish(transport_complete=flag)
    with pytest.raises(ValueError):
        rec.finish(transport_complete=True)
    assert rec.record()["http"]["sha256"] is None


@pytest.mark.parametrize("bad", [
    {"phase": None}, {"phase": "paid"}, {"phase": []}, {"scope": "incomplete"},
    {"scope": "json"}, {"status": 103}, {"status": 600}, {"status": 200.0}, {"status": True},
    {"at": ""}, {"at": "2026-02-29T01:00:00Z"}, {"at": "2026-01-01T01:00:00+00:00"},
    {"at": "2026-01-01T01:00:00.0000001Z"}, {"at": "2026-01-01T24:00:00Z"},
    {"expected_bytes": False}, {"expected_bytes": 2**53}, {"expected_bytes": -1},
    {"budget": 0}, {"budget": True}, {"budget": 20.0}, {"budget": -1},
])
def test_no_implicit_coercion(bad):
    with pytest.raises(ValueError, match="^invalid observation$"):
        recorder(**bad)


def test_budget_does_not_limit_application_consumption():
    piece = b"x" * 8192
    r = recorder(budget=16384)
    for _ in range(2048):
        r.update(piece)
    res = r.finish(transport_complete=True)
    assert res["http"]["bytes"] == 16777216 and res["http"]["sha256"] is None
    assert res["reason"] == "hash_budget"
