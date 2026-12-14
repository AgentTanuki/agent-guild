"""One public correction from vet402 and synthetic integrity controls. No network."""
import base64
from copy import deepcopy
from hashlib import sha256
import importlib.util
import json
from pathlib import Path
import subprocess
import sys

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import pytest


ROOT = Path(__file__).resolve().parents[3]
DATA = ROOT / "verifiers" / "delivery" / "2026-12-14"
SOURCE = ROOT / "sdk" / "agentguild_delivery.py"
spec = importlib.util.spec_from_file_location("observations", SOURCE)
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)
ID = "60b460eb-f187-4e12-aa58-302ddde49f24"
PAIR = (DATA / "receipt-pair.json").read_bytes()
OLD = "c78ca8f4976d7ba3e74eca51037be377693d4a247a7bce66be4cf1e2c3c5869d"
NEW = "8720a33ba074f58869c89f470b717bc9b432b2bc8cd0f6d922bf630672eb140a"


def checked(records, **kwargs):
    answer = tool.inspect(records, **{"purchase_id": ID, **kwargs})
    assert answer["authorizes_payment"] is answer["authorizes_replay"] is False
    assert answer["verifies_transfer"] is answer["verifies_delivery"] is False
    assert answer["hold_new_payment"] is answer["requires_fresh_check"] is True
    return answer


def test_monitor_reversed_and_repeated():
    new, old = json.loads(PAIR)
    result = checked([new, old], previous_sha256=OLD)
    assert result["state"] == "observed" and result["selected_sha256"] == NEW
    assert result["reported_outcome"] == "settled"
    assert result["reported_status"] == 503 and result["body_bytes"] == 491
    assert result["flags"] == ["later_settlement_report", "non_200", "delivery_unestablished"]
    assert [x["sha256"] for x in result["history"]] == [OLD, NEW]
    assert checked([old, new, old, new], previous_sha256=NEW) == result
    assert tool.read_saved(PAIR, purchase_id=ID) == result
    # The response's unsigned "current" label cannot choose the winning receipt.
    envelope = {"purchase_id": ID, "current": old, "history": [new]}
    assert tool.read_saved(json.dumps(envelope).encode(), purchase_id=ID) == result


def test_first_observation_does_not_release_payment():
    new, old = json.loads(PAIR)
    early = checked([old])
    assert early["state"] == "observed" and early["reported_outcome"] == "settle_failed"
    assert early["next_check"] == "look_for_later_settlement"
    assert "settlement_unresolved" in early["flags"]
    assert checked([old], previous_sha256=NEW)["reason"] == "missing_saved_receipt"
    assert checked([new])["reason"] == "incomplete_history"
    assert checked([new, old], purchase_id="1" + ID[1:])["reason"] == "purchase"


@pytest.mark.parametrize("field,value", [
    ("asset", "0x" + "1"*40), ("issued_at", "2026-12-15T00:00:00Z"),
    ("amount_paid", "1000"), ("http_status", 200), ("supersedes", None),
    ("network", "eip155:137"), ("pay_to", "0x" + "2"*40), ("response_bytes", 492),
    ("response_sha256", "0"*64), ("delivery", "delivered"), ("rules_version", "new")])
def test_signed_field_edits_refused_even_with_recomputed_hash(field, value):
    new, old = json.loads(PAIR)
    new["receipt"][field] = value
    new["receipt_sha256"] = sha256(b"vet402-purchase-receipt.v1." +
                                  tool._canonical(new["receipt"])).hexdigest()
    assert checked([new, old])["state"] == "hold"


@pytest.mark.parametrize("field,value", [
    ("alg", "none"), ("kid", "test"), ("value", "a"), ("value", "?" * 32), ("value", None)])
def test_changed_verifier_or_signature(field, value):
    records = json.loads(PAIR)
    records[0]["signature"][field] = value
    assert checked(records)["state"] == "hold"


@pytest.mark.parametrize("raw", [b"{}", b"", b'{"history":null}', b"[]", b"null", b"[null]",
                                  b'{"a":1,"a":2}', b"x"*1048577, b"[" * 1500, b"\xfe"])
def test_parse_errors_hold_without_echoing_input(raw):
    out = tool.read_saved(raw, purchase_id=ID)
    assert out["state"] == "hold" and out["hold_new_payment"] is True
    assert out["authorizes_replay"] is out["authorizes_payment"] is False
    assert "selected_sha256" not in out


def test_same_signed_document_with_duplicate_keys_refused():
    raw = PAIR.replace(b'"amount_paid": "10000"', b'"amount_paid": "0","amount_paid": "10000"')
    assert raw != PAIR
    assert tool.read_saved(raw, purchase_id=ID)["state"] == "hold"


@pytest.fixture
def synthetic(monkeypatch):
    # Fresh, isolated test key. The deployed reader never accepts caller-supplied keys.
    sk = Ed25519PrivateKey.generate()
    enc = lambda x: base64.urlsafe_b64encode(x).decode().rstrip("=")
    monkeypatch.setattr(tool, "PUBLIC", enc(sk.public_key().public_bytes_raw()))
    def signed(template, *, bad_terms=False, **updates):
        result = deepcopy(template)
        d = result["receipt"]
        d.update(updates)
        terms = {k: d[k] for k in ("resource_key", "method", "network", "asset", "scheme", "pay_to")}
        terms.update(v="x402-terms.v1", amount=d["amount_quoted"])
        d["terms_hash"] = "x402-terms.v1:" + ("0"*64 if bad_terms else sha256(tool._canonical(terms)).hexdigest())
        wire = b"vet402-purchase-receipt.v1." + tool._canonical(d)
        result["receipt_sha256"] = sha256(wire).hexdigest()
        result["signature"]["value"] = enc(sk.sign(wire))
        return result
    return signed


def test_signed_fork_and_incompatible_successors(synthetic):
    newer, older = json.loads(PAIR)
    old = synthetic(older)
    new = synthetic(newer, supersedes=old["receipt_sha256"])
    assert checked([new, old])["state"] == "observed"
    fork = synthetic(new, rules_version="other")
    assert checked([old, new, fork])["reason"] == "fork"
    assert checked([old, synthetic(new, response_bytes=600)])["reason"] == "observation_changed"
    assert checked([old, synthetic(new, resource_key="another.invalid")])["reason"] == "observation_changed"
    assert checked([old, synthetic(new, issued_at=older["receipt"]["issued_at"])])["reason"] == "reversed_clock"
    assert checked([old, synthetic(new, bad_terms=True)])["reason"] == "terms"
    later = dict(supersedes=new["receipt_sha256"], issued_at="2026-12-15T11:00:00Z")
    assert checked([new, old, synthetic(old, **later)])["reason"] == "settlement_conflict"
    replaced = synthetic(new, tx_ref=dict(kind="tx", value="0x"+"a"*64), **later)
    assert checked([new, old, replaced])["reason"] == "settlement_conflict"


def test_202_and_201_are_different(synthetic):
    new = json.loads(PAIR)[0]
    pending = synthetic(new, supersedes=None, http_status=202, delivery="not_established")
    result = checked([pending])
    assert result["next_check"] == "match_transfer_and_check_existing_job"
    assert result["flags"] == ["non_200", "accepted_pending", "delivery_unestablished"]
    created = synthetic(pending, http_status=201, delivery="delivered")
    assert checked([created])["flags"] == ["non_200"]


@pytest.mark.parametrize("kw", [
    dict(response_bytes=True), dict(http_status=True), dict(scheme="exact"),
    dict(amount_quoted="00"), dict(network="eip155:137"), dict(response_basis="unknown"),
    dict(pay_to="0x"+"0"*40), dict(issued_at="not a date"), dict(delivery="invalid"),
    dict(content_type_match=1), dict(outcome="settle_failed"), dict(response_bytes=None)])
def test_unsupported_profiles_hold_even_if_signed(synthetic, kw):
    new = json.loads(PAIR)[0]
    assert checked([synthetic(new, supersedes=None, **kw)])["state"] == "hold"


def test_cli():
    for raw, code in [(PAIR, 0), (b"{}", 1)]:
        result = subprocess.run([sys.executable, "-I", str(SOURCE), "--purchase-id", ID],
                                input=raw, capture_output=True, timeout=10)
        assert result.returncode == code and not result.stderr
        assert json.loads(result.stdout)["authorizes_payment"] is False
        assert b"pay_to" not in result.stdout and b"resource_key" not in result.stdout


def test_integrity_and_subset_counts():
    index = json.loads((DATA / "index.json").read_bytes())
    views = {}
    for name, expected in index["files"].items():
        raw = (DATA / name).read_bytes()
        assert len(raw) == expected["bytes"] and sha256(raw).hexdigest() == expected["sha256"]
        if name.endswith(".jsonl"):
            views[name] = [json.loads(line) for line in raw.splitlines()]
    rows = views["base.jsonl"] + views["polygon.jsonl"]
    event = lambda r: (r["network"], r["transaction"], r["log_index"])
    assert len(rows) == len(set(map(event, rows))) == 298
    assert sorted(views["non-200.jsonl"], key=event) == sorted(
        [r for r in rows if r["status"] != 200], key=event)
    assert sorted(views["revisions.jsonl"], key=event) == sorted(
        [r for r in rows if len(r.get("revisions", [])) > 1], key=event)
    assert all(r["fresh_check_required"] and not r["delivery_verified_by_ag"] and
               not r["independence_verified"] and not r["authorizes_payment"] and
               not r["authorizes_replay"] for r in rows)
    assert len(views["non-200.jsonl"]) == len(views["revisions.jsonl"]) == 7
    assert sum(r["body_sha256"] is None for r in rows) == 4
    assert sum(r["status"] == 202 for r in rows) == 2
    assert sum(len(r.get("reported_identical_retry_times", [])) for r in rows) == 3
