"""Local HTTP buyer journey. No real wallet, transaction or external service."""
from datetime import datetime, timedelta, timezone
import json

import pytest
from fastapi.testclient import TestClient

from app import crypto, main, payments, state, watchlist, x402
from app.store import Store
from tests.test_payment_identifier import _pid, _with_pid
from tests.test_x402_v2 import FakeFacilitator, PAY_TO, make_payload, sig_header


@pytest.fixture
def buyer(tmp_path, monkeypatch):
    monkeypatch.setenv("GUILD_BILLING_ENFORCED", "1")
    monkeypatch.setenv("GUILD_X402_ENABLED", "1")
    monkeypatch.setenv("GUILD_X402_PAY_TO", PAY_TO)
    monkeypatch.setenv("GUILD_X402_NETWORK", "eip155:84532")
    db = Store(path=str(tmp_path / "guild.json"))
    for module in (main, state):
        monkeypatch.setattr(module, "store", db)
    fac = FakeFacilitator()
    monkeypatch.setattr(x402, "_facilitator", lambda: fac)
    client = TestClient(main.app)
    return client, db, fac


def ring(db):
    a, b = [db.register_agent(n, ["example"], {}) for n in ("Alpha", "Beta")]
    for issuer, subject in [(a, b), (b, a)]:
        db.add_custodial_attestation(issuer, subject, "example", 1.0, "task", "")
    return a, b


def test_free_preview_no_data_no_sale_and_known_owned_only(buyer):
    client, db, fac = buyer
    assert client.get("/.well-known/agent-guild.json").json()["watchlist"] == watchlist.offer()
    empty = client.get("/flags/preview").json()
    assert not empty["version"] and not empty["evidence_url"] and empty["count"] == 0
    assert empty["basic"]["cost_credits"] == 5 and empty["signed"]["cost_credits"] == 50
    assert client.get("/flags/evidence").status_code == 422
    key = client.post("/billing/trial").json()["key"]
    before = db.get_account(key)["balance"]
    a, b = ring(db)
    ready = client.get("/flags/preview").json()
    assert ready["version"] and ready["count"] == 2
    assert all(n not in json.dumps(ready) for n in (a["id"], b["id"], "Alpha", "Beta"))
    for agent in (a, b):
        db.agents[agent["id"]]["first_party"] = True
    owned = client.get("/flags/preview").json()
    assert owned["coverage"]["known_first_party_count"] == 2
    assert not owned["evidence_url"]
    assert client.get(ready["evidence_url"], headers={"X-API-Key": key}).status_code == 409
    assert not fac.settle_calls and db.get_account(key)["balance"] == before


def test_one_payment_one_export_replay_after_graph_change(buyer, monkeypatch):
    client, db, fac = buyer
    a, b = ring(db)
    preview = client.get("/flags/preview").json()
    path = preview["evidence_url"]
    preq = payments.signed_watchlist_request(preview["version"])
    payment = _with_pid(make_payload(preq, cost=preq.cost), _pid())
    headers = {"PAYMENT-SIGNATURE": sig_header(payment)}
    resp = client.get(path, headers=headers)
    assert resp.status_code == 200 and len(fac.settle_calls) == 1
    pack = resp.json()
    doc = pack["document"]
    assert doc["version"] == preview["version"] and doc["coverage"] == preview["coverage"]
    assert doc["watchlist_id"] == watchlist.snapshot(doc["flagged"], 0.4)["watchlist_id"]
    assert all(c["distinct_nonself_reviewers"] == 1 and c["latest_included_at"]
               and c["linked_delivery_tasks"] == 0 for c in doc["context"])
    assert crypto.verify_jcs(doc, pack["signature"], db.guild_identity()["public_key"])
    assert client.post("/flags/evidence/verify", json=pack).json()["valid"]
    assert db.settled_revenue_headline()["external_settled_revenue_usd"] == 0
    db.add_custodial_attestation(a, b, "example", 1.0, "task2", "")
    assert client.get("/flags/preview").json()["version"] != preview["version"]
    stale = _with_pid(make_payload(preq, cost=preq.cost), _pid())
    denied = client.get(path, headers={"PAYMENT-SIGNATURE": sig_header(stale)})
    assert denied.status_code == 409 and "not_charged" in denied.text
    replay = client.get(path, headers=headers)
    assert replay.content == resp.content and len(fac.settle_calls) == 1


def test_signature_tampering_expiry_and_wrong_issuer(buyer):
    client, db, _ = buyer
    ring(db)
    pack = watchlist.issue(db, watchlist.preview(db)["version"])
    d = pack["document"]
    assert watchlist.verify(db, pack)["valid"]
    mutated = dict(pack, document={**d, "context": []})
    assert not watchlist.verify(db, mutated)["authentic"]
    expired = {**d, "issued_at": (datetime.now(timezone.utc)-timedelta(days=2)).isoformat(),
               "expires_at": (datetime.now(timezone.utc)-timedelta(days=1)).isoformat()}
    sig = crypto.sign_jcs(expired, db.guild_identity()["private_key"])
    result = watchlist.verify(db, {"document": expired, "signature": sig})
    assert result["authentic"] and not result["valid"] and not result["unexpired"]
    priv, pub = crypto.generate_keypair()
    other = {**d, "issuer": crypto.did_from_public_key(pub)}
    forged = {"document": other, "signature": crypto.sign_jcs(other, priv)}
    assert not watchlist.verify(db, forged)["valid"]
    for invalid in [{}, {"document": 42}, {"document": d, "signature": 1}]:
        assert not client.post("/flags/evidence/verify", json=invalid).json()["valid"]


def test_evidence_failure_and_credential_errors_no_charge(buyer, monkeypatch):
    client, db, fac = buyer
    ring(db)
    preview = client.get("/flags/preview").json()
    path = preview["evidence_url"]
    wrong = payments.signed_watchlist_request("we1_" + "1" * 64)
    payment = make_payload(wrong, cost=wrong.cost)
    assert client.get(path, headers={"PAYMENT-SIGNATURE": sig_header(payment)}).status_code == 402
    key = client.post("/billing/trial").json()["key"]
    before = db.get_account(key)["balance"]
    monkeypatch.setattr(crypto, "sign_jcs", lambda *_: "00" * 64)
    assert client.get(path, headers={"X-API-Key": key}).status_code == 409
    assert db.get_account(key)["balance"] == before and not fac.settle_calls
