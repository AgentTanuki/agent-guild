"""Free offline checks on real local routes, fake facilitator and generated test keys."""
from datetime import datetime, timedelta, timezone
import importlib.util
import json
from pathlib import Path

import pytest

from app import crypto, payments, watchlist, x402
from tests.test_watchlist_evidence import buyer, ring
from tests.test_x402_v2 import make_payload, sig_header

ROOT = Path(__file__).resolve().parents[3]
SDK = ROOT / "sdk" / "agentguild_watchlist.py"
spec = importlib.util.spec_from_file_location("watchlist_local", SDK)
local = importlib.util.module_from_spec(spec)
spec.loader.exec_module(local)
NOW = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)


def encoded(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode()


def safety(doc):
    assert doc["authorizes_payment"] is doc["authorizes_replay"] is doc["establishes_safety"] is False
    assert not any(word in json.dumps(doc) for word in ("agent_id", "Alpha", "Beta", "secret"))


def test_portable_example_has_one_stale_subject():
    example = json.loads((ROOT / "verifiers/watchlist/local-example.json").read_bytes())
    assert example["synthetic"] is True
    pins = example["pins"]
    before = encoded(example["basic"])
    got = local.verify_basic(before, expected_watchlist_id=pins["watchlist_id"])
    assert got["state"] == "snapshot_match" and got["count"] == 2
    pack = encoded(example["export"])
    kwargs = dict(expected_watchlist_id=pins["watchlist_id"], expected_version=pins["version"],
                  expected_issuer=pins["issuer"], now=datetime.fromisoformat(example["clock"]))
    strict = local.verify_signed(pack, **kwargs, max_age_seconds=86400)
    assert strict["state"] == "hold" and strict["evidence"]["older_than_limit"] == 1
    assert strict["issuer_authenticated"] is strict["in_validity_window"] is True
    assert local.verify_signed(pack, **kwargs, max_age_seconds=5*86400)["state"] == "signed_match"
    safety(strict)


def test_live_contract_in_one_local_transaction(buyer):
    client, db, facilitator = buyer
    ring(db)
    preview = client.get("/flags/preview").json()
    checker = preview["local_check"]
    assert checker["cost_credits"] == 0 and "flagged" not in preview
    assert client.get(checker["source"]).content == SDK.read_bytes()
    req = payments.flags_request()
    offered = x402.bazaar_extension(req)["info"]["output"]
    assert set(offered["example"]) == set(offered["schema"]["required"]) == set(checker["basic"]["required"])
    assert not ({"flags", "suspicion"} & set(offered["example"]))
    assert not facilitator.settle_calls
    payload = make_payload(req, cost=req.cost)
    reply = client.get(preview["basic"]["path"], headers={"PAYMENT-SIGNATURE": sig_header(payload)})
    assert reply.status_code == 200 and len(facilitator.settle_calls) == 1
    assert set(offered["example"]) <= set(reply.json())
    check = local.verify_basic(reply.content, expected_watchlist_id=preview["watchlist_id"])
    assert check["state"] == "snapshot_match" and check["count"] == 2
    assert check["matches_pinned_content"] and not check["issuer_authenticated"]
    assert len(facilitator.settle_calls) == 1
    safety(check)


def test_empty_default_matches_and_nondefault_does_not(buyer):
    _, db, _ = buyer
    e = watchlist.preview(db)
    r = watchlist.buyer_listing(db, 0.4)
    assert local.verify_basic(encoded(r), expected_watchlist_id=e["watchlist_id"])["count"] == 0
    other = watchlist.buyer_listing(db, 0.5)
    assert local.verify_basic(encoded(other), expected_watchlist_id=other["watchlist_id"])["state"] == "hold"


@pytest.mark.parametrize("change", [
    "pin", "count", "hidden", "omitted", "nested", "wrong_type", "citation", "legacy",
    "duplicate", "collision", "nan", "truncated", "version", "precision", "unsupported",
])
def test_basic_negative(buyer, change):
    _, db, _ = buyer
    ring(db)
    d = watchlist.buyer_listing(db, 0.4)
    pin = d["watchlist_id"]
    if change == "pin":
        pin = "wl1_" + "f"*64
    elif change == "count":
        d["count"] = False
    elif change == "hidden":
        d["flagged"].pop()
        d["count"] = 1
    elif change == "omitted":
        del d["citation"]
    elif change == "nested":
        d["flagged"][0]["name"] = "secret"
    elif change == "wrong_type":
        d["flagged"][0]["suspicion"] = True
    elif change == "citation":
        d["citation"]["optional"] = "false"
    elif change == "legacy":
        d = dict(flags=[], suspicion=0.02)
    elif change == "duplicate":
        d["flagged"][1] = d["flagged"][0]
    elif change == "version":
        d["min_suspicion"] = 0.4
    elif change == "unsupported":
        d["flagged"][0]["second_name"] = "alias"
    raw = encoded(d)
    if change == "collision":
        raw = b'{"count":2,' + raw[1:]
    elif change == "nan":
        raw = b'{"unstable":NaN,' + raw[1:]
    elif change == "truncated":
        raw = raw[:-2]
    elif change == "precision":
        raw = b'{"precision":0.49999999999999999999,' + raw[1:]
    got = local.verify_basic(raw, expected_watchlist_id=pin)
    assert got["state"] == "hold"
    safety(got)


@pytest.fixture
def packed(buyer):
    _, db, _ = buyer
    ring(db)
    p = watchlist.preview(db)
    export = watchlist.issue(db, p["version"])
    pins = dict(expected_watchlist_id=p["watchlist_id"], expected_version=p["version"],
                expected_issuer=db.guild_did(), now=datetime.fromisoformat(export["document"]["issued_at"]),
                max_age_seconds=3600)
    return db, export, pins


def test_signed_pack_valid_on_issue_only_until_expiry(packed):
    db, export, pins = packed
    assert watchlist.verify(db, export)["valid"]
    issued = pins["now"]
    for delta, valid in ((-0.000001, False), (0, True), (3599, True), (86400, False), (86401, False)):
        t = issued+timedelta(seconds=delta)
        got = local.verify_signed(encoded(export), **{**pins, "now":t, "max_age_seconds":100000})
        assert got["issuer_authenticated"] and got["matches_pinned_content"]
        assert got["in_validity_window"] is valid
        assert got["state"] == ("signed_match" if valid else "hold")
        safety(got)


def sign_fixture(db, export, pins):
    doc = export["document"]
    material = {k:v for k,v in doc.items() if k not in ("version", "issuer", "issued_at", "expires_at")}
    doc["version"] = pins["expected_version"] = watchlist._version(material)
    export["signature"] = crypto.sign_jcs(doc, db.guild_identity()["private_key"])


@pytest.mark.parametrize("age,matched,missing,old", [
    (3600, True, 0, 0), (3600.000001, False, 0, 1), (86400*35, False, 0, 1), (None, False, 1, 0)])
def test_fresh_export_does_not_refresh_evidence_for_each_subject(packed, age, matched, missing, old):
    db, export, pins = packed
    d = export["document"]
    d["issued_at"] = NOW.isoformat()
    d["expires_at"] = (NOW+timedelta(days=1)).isoformat()
    d["context"][0]["latest_included_at"] = (NOW-timedelta(seconds=age)).isoformat() if age else None
    d["context"][1]["latest_included_at"] = NOW.isoformat()
    d["coverage"]["latest_included_at"] = NOW.isoformat()
    pins["now"] = NOW
    sign_fixture(db, export, pins)
    got = local.verify_signed(encoded(export), **pins)
    assert got["issuer_authenticated"] and got["in_validity_window"]
    assert got["evidence"]["all_subjects_recent"] is matched
    assert got["evidence"]["undated"] == missing and got["evidence"]["older_than_limit"] == old
    assert got["state"] == ("signed_match" if matched else "hold")
    safety(got)


@pytest.mark.parametrize("change", [
    "wrong_issuer", "wrong_list", "wrong_version", "unknown_contract", "bad_size", "duplicate",
    "excessive", "too_deep", "bad_signature", "unsigned", "tamper", "naive", "max_age",
    "invalid_age", "wrong_key", "spoof", "bad_issuer", "not_bytes", "expiry", "context",
    "trailing", "bad_count", "missing_date", "unicode", "future", "recomputed", "bad_version",
])
def test_bad_export_stays_on_hold(packed, change):
    db, export, pins = packed
    d = export["document"]
    if change in ("wrong_issuer", "wrong_list", "wrong_version"):
        key = dict(wrong_issuer="expected_issuer", wrong_list="expected_watchlist_id",
                   wrong_version="expected_version")[change]
        pins[key] += "1"
    if change == "unknown_contract":
        d["contract"] = "AGWL-1/9.0"
    if change == "bad_size":
        export["signature"] += "00"
    if change == "bad_signature":
        export["signature"] = "0"*128
    if change == "unsigned":
        del export["signature"]
    if change == "tamper":
        d["scope"] = "secret"
    if change == "naive":
        pins["now"] = pins["now"].replace(tzinfo=None)
    if change == "max_age":
        pins["max_age_seconds"] = True
    if change == "invalid_age":
        pins["max_age_seconds"] = -1
    if change in ("wrong_key", "spoof"):
        private, public = crypto.generate_keypair()
        if change == "spoof":
            d["issuer"] = crypto.did_from_public_key(public)
        export["signature"] = crypto.sign_jcs(d, private)
    if change == "bad_issuer":
        d["issuer"] = pins["expected_issuer"] = "did:key:z" + "z"*48
    if change == "expiry":
        d["expires_at"] = (pins["now"]+timedelta(days=2)).isoformat()
    if change == "context":
        d["context"].reverse()
    if change == "bad_count":
        d["coverage"]["flagged_count"] = 1
    if change == "missing_date":
        del d["context"][0]["latest_included_at"]
    if change == "future":
        d["context"][0]["latest_included_at"] = (pins["now"]+timedelta(seconds=1)).isoformat()
    if change == "recomputed":
        d["flagged"][0]["name"] += "edited"
    if change in {"expiry","context","bad_count","missing_date","future","recomputed","bad_issuer"}:
        sign_fixture(db, export, pins)
    if change == "bad_version":
        d["version"] = pins["expected_version"] = "we1_" + "0"*64
        export["signature"] = crypto.sign_jcs(d, db.guild_identity()["private_key"])
    raw = encoded(export)
    if change == "duplicate":
        raw = b'{"signature":"ignored",' + raw[1:]
    if change == "excessive":
        raw = raw.ljust(2097153)
    if change == "too_deep":
        raw = b"["*3000 + b"]"*3000
    if change == "unicode":
        raw = b"\xff"
    if change == "not_bytes":
        raw = raw.decode()
    if change == "trailing":
        raw += b"{}"
    got = local.verify_signed(raw, **pins)
    assert got["state"] == "hold" and "issuer_authenticated" not in got
    safety(got)
