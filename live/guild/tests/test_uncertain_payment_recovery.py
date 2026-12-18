"""No live transfers. An uncertain settlement must not invite a new signature."""
import json
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest

from app import main, mcp_server, payments, watchlist, x402, x402_confirm
from tests.test_mcp_watchlist import BUY
from tests.test_mcp_x402 import _call
from tests.test_payment_recovery_no_identifier import _anchor, fac, mainnet_store
from tests.test_watchlist_evidence import ring
from tests.test_x402_v2 import make_payload, sig_header


@pytest.mark.parametrize("route", ["http", "mcp"])
@pytest.mark.parametrize("mode", ["delay", "timeout", "missing_tx", "inconsistent_network"])
def test_unknown_outcome_has_no_new_checkout(mainnet_store, fac, monkeypatch, route, mode):
    db = mainnet_store()
    monkeypatch.setattr(main, "store", db)
    monkeypatch.setattr(mcp_server, "store", db)
    _anchor(monkeypatch)
    ring(db)
    preview = watchlist.preview(db)
    preq = payments.signed_watchlist_request(preview["version"])
    payment = make_payload(preq, cost=preq.cost)
    pid = payments.internal_recovery_id(payment, preq)
    monkeypatch.setattr(x402_confirm, "confirm_settlement",
                        lambda *a, **kw: {"confirmed": False})
    def attempt(p, r):
        fac.settle_calls.append((p, r))
        if mode == "timeout":
            raise TimeoutError("private diagnostic")
        return SimpleNamespace(success=True, error_reason=None,
                               transaction="" if mode == "missing_tx" else "0x" + "ab" * 32,
                               network="eip155:84532" if mode == "inconsistent_network" else r.network,
                               payer=p.payload["authorization"]["from"])
    monkeypatch.setattr(fac, "settle", attempt)
    if route == "http":
        response = TestClient(main.app).get(preview["evidence_url"], headers={
            "PAYMENT-SIGNATURE": sig_header(payment)})
        assert response.status_code == 409
        for header in ("PAYMENT-REQUIRED", "WWW-Authenticate", "PAYMENT-RESPONSE", "Retry-After"):
            assert header not in response.headers
        assert "no-store" in response.headers["Cache-Control"]
        data = response.json()["detail"]
    else:
        call = _call(BUY, {"version": preview["version"], "x402_payment": payment.model_dump(
            by_alias=True, exclude_none=True)})
        assert call.is_error and "private diagnostic" not in call.content[0].text
        data = call.structured_content
    assert len(fac.settle_calls) == 1
    assert db.x402_payment_id_get(pid)["status"] in ("settling", "settled_unconfirmed")
    assert data["error"] == "payment_pending"
    assert data["reason"] == ("settlement_unconfirmed" if mode == "delay"
                              else "settlement_state_unknown")
    assert data["lost_response"]["hold_new_signatures"] is True
    assert data["lost_response"]["authorizes_payment"] is False
    assert data["lost_response"]["authorizes_replay"] is False
    assert data["lost_response"]["cost_credits"] == 0
    assert not {"accepts", "acquire", "retryable", "settlement", "extensions", "signature",
                "document", "claim_passport", "x402Version"} & set(data)
    assert not any(e["type"] == "paid_offer_shown" for e in db.events)
    for secret in ("private diagnostic", payment.payload["signature"], pid):
        assert secret not in json.dumps(data)
