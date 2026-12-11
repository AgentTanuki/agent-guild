"""Synthetic settlements only. Restart both backends before confirming."""
import copy

import pytest
from fastapi.testclient import TestClient

from app import main, mcp_server, payments, watchlist, x402, x402_confirm
from tests.test_mcp_watchlist import BUY, never
from tests.test_mcp_x402 import _call
from tests.test_payment_identifier import _pid, _with_pid
from tests.test_payment_recovery_no_identifier import _anchor, fac, mainnet_store
from tests.test_watchlist_evidence import ring
from tests.test_x402_v2 import make_payload, sig_header


@pytest.mark.parametrize("via_mcp", [False, True])
@pytest.mark.parametrize("explicit_id", [False, True])
def test_delayed_confirmation_restores_original_export(
        mainnet_store, fac, monkeypatch, via_mcp, explicit_id):
    db = mainnet_store()
    monkeypatch.setattr(main, "store", db)
    monkeypatch.setattr(mcp_server, "store", db)
    _anchor(monkeypatch)
    confirmations = iter([False, False, True])
    monkeypatch.setattr(x402_confirm, "confirm_settlement",
                        lambda *a, **kw: {"confirmed": next(confirmations)})
    a, b = ring(db)
    preview = watchlist.preview(db)
    version, path = preview["version"], preview["evidence_url"]
    preq = payments.signed_watchlist_request(version)
    payment = make_payload(preq, cost=preq.cost)
    pid = _pid() if explicit_id else payments.internal_recovery_id(payment, preq)
    if explicit_id:
        payment = _with_pid(payment, pid)
    headers = {"PAYMENT-SIGNATURE": sig_header(payment)}
    wire = payment.model_dump(by_alias=True, exclude_none=True)
    args = {"version": version, "x402_payment": wire}
    client = TestClient(main.app)
    if via_mcp:
        first = client.get(path, headers=headers)
        assert first.status_code == 402 and "settlement_unconfirmed" in first.text
    else:
        first = _call(BUY, args)
        assert first.is_error and first.structured_content["reason"] == "settlement_unconfirmed"
    assert len(fac.settle_calls) == 1
    original = db.x402_payment_id_get(pid)["pending_watchlist"]
    assert original["document"]["version"] == version
    # A new identifier cannot claim the old transfer by presenting its nonce.
    changed = _with_pid(payment, _pid())
    other = client.get(path, headers={"PAYMENT-SIGNATURE": sig_header(changed)})
    assert other.status_code == 409 and "original_payment_required" in other.text
    db.add_custodial_attestation(a, b, "example", 1.0, "task2", "")
    db = mainnet_store()
    monkeypatch.setattr(main, "store", db)
    monkeypatch.setattr(mcp_server, "store", db)
    assert watchlist.preview(db)["version"] != version
    monkeypatch.setattr(x402.time, "time", lambda: float(
        payment.payload["authorization"]["validBefore"]) + 300)
    monkeypatch.setattr(watchlist, "issue", never)
    monkeypatch.setattr(x402, "_facilitator", never)
    bad = copy.deepcopy(payment)
    bad.payload["signature"] = "0x" + "cd" * 65
    assert client.get(path, headers={"PAYMENT-SIGNATURE": sig_header(bad)}).status_code == 409
    pending = client.get(path, headers=headers)
    assert pending.status_code == 402 and "settlement_unconfirmed" in pending.text
    if via_mcp:
        result = _call(BUY, args)
        assert not result.is_error and result.structured_content == original
        body = result.content[0].text.encode()
    else:
        result = client.get(path, headers=headers)
        assert result.status_code == 200 and result.json() == original
        body = result.content
    replay = client.get(path, headers=headers)
    assert replay.content == body
    assert replay.headers["cache-control"] == "private, no-store"
    assert len(fac.settle_calls) == 1
    assert "pending_watchlist" not in db.x402_payment_id_get(pid)


def test_retry_after_confirmed_append_does_not_book_twice(mainnet_store, fac, monkeypatch):
    db = mainnet_store()
    monkeypatch.setattr(main, "store", db)
    _anchor(monkeypatch)
    monkeypatch.setattr(x402_confirm, "confirm_settlement",
                        lambda *a, **kw: {"confirmed": False})
    ring(db)
    info = watchlist.preview(db)
    preq = payments.signed_watchlist_request(info["version"])
    payment = make_payload(preq, cost=preq.cost)
    pid = payments.internal_recovery_id(payment, preq)
    headers = {"PAYMENT-SIGNATURE": sig_header(payment)}
    client = TestClient(main.app)
    path = info["evidence_url"]
    assert "settlement_unconfirmed" in client.get(path, headers=headers).text
    # Simulate the persisted state after the append but before the id transition.
    rec = db.x402_payment_id_get(pid)
    db.record_x402_payment(preq.operation, preq.cost,
                           {**rec["settlement_record"], "confirmed": True,
                            "ok": True, "status": "settled_confirmed"})
    db = mainnet_store()
    monkeypatch.setattr(main, "store", db)
    monkeypatch.setattr(x402_confirm, "confirm_settlement",
                        lambda *a, **kw: {"confirmed": True})
    assert client.get(path, headers=headers).json() == rec["pending_watchlist"]
    assert len(fac.settle_calls) == 1
    assert sum(row.get("status") == "settled_confirmed" for row in db.billing_log) == 1
