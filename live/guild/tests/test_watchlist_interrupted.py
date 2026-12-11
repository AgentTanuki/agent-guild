"""A lost facilitator reply must never turn a stale preview into a new sale."""
import pytest
from fastapi.testclient import TestClient

from app import main, payments, x402
from tests.test_payment_crash_recovery import _lookup_stub
from tests.test_payment_recovery_no_identifier import (
    _anchor, fac, mainnet_store,
)
from tests.test_watchlist_evidence import ring
from tests.test_x402_cdp_settlement import _receipt, _serve_receipt
from tests.test_x402_v2 import make_payload, sig_header


@pytest.mark.parametrize("used", [True, False], ids=["nonce-used", "nonce-unused"])
def test_interrupted_watchlist_after_graph_change(mainnet_store, fac, monkeypatch, used):
    db = mainnet_store()
    monkeypatch.setattr(main, "store", db)
    _anchor(monkeypatch)
    client = TestClient(main.app)
    a, b = ring(db)
    preview = client.get("/flags/preview").json()
    url = preview["evidence_url"]
    request = payments.signed_watchlist_request(preview["version"])
    payload = make_payload(request, cost=request.cost)
    pid = payments.internal_recovery_id(payload, request)
    headers = {"PAYMENT-SIGNATURE": sig_header(payload)}
    _serve_receipt(monkeypatch, _receipt(amount=request.cost * x402.ATOMIC_PER_CREDIT))

    settle = fac.settle

    def interrupted(payment, requirements):
        if used:
            settle(payment, requirements)
        else:
            fac.settle_calls.append((payment, requirements))
        raise TimeoutError("lost facilitator response")

    monkeypatch.setattr(fac, "settle", interrupted)
    first = client.get(url, headers=headers)
    assert first.status_code == 402 and "settlement_state_unknown" in first.text
    staged = db.x402_payment_id_get(pid)["pending_watchlist"]
    assert staged["document"]["version"] == preview["version"]
    assert staged["signature"] not in first.text
    db.add_custodial_attestation(a, b, "example", 1.0, "task2", "")

    # Restart with only the durable record. Even the original graph is gone.
    db = mainnet_store()
    monkeypatch.setattr(main, "store", db)
    assert client.get("/flags/preview").json()["version"] != preview["version"]
    auth = payload.payload["authorization"]
    tx = fac.settled_nonces.get(auth["nonce"])
    _lookup_stub(monkeypatch, {"used": None, "definitive": False, "reason": "rpc_timeout"})
    retry = client.get(url, headers=headers)
    assert retry.status_code == 402 and "settlement_state_unknown" in retry.text
    assert db.x402_payment_id_get(pid)["pending_watchlist"] == staged
    if used:
        # A negative read can be followed by a late confirmed transfer.
        _lookup_stub(monkeypatch, {"used": False, "definitive": True})
        assert "settlement_state_unknown" in client.get(url, headers=headers).text
        assert db.x402_payment_id_get(pid)["pending_watchlist"] == staged
    lookups = _lookup_stub(monkeypatch, {"used": used, "definitive": True,
                                         "transaction": tx})
    if not used:
        # An unused live nonce can still settle. A stale head, missing
        # response or nonzero state cannot authorize a replacement either.
        pending = client.get(url, headers=headers)
        assert pending.status_code == 402 and "settlement_state_unknown" in pending.text
        assert db.x402_payment_id_get(pid)["pending_watchlist"] == staged
        deadline = int(auth["validBefore"])
        monkeypatch.setattr(x402.time, "time", lambda: deadline + 600)
        state = {"time": deadline - 1, "value": None}

        def rpc(url, method, params):
            if method == "eth_getBlockByNumber":
                assert params == ["finalized", False]
                return {"timestamp": hex(state["time"]), "number": "0xabc"}
            assert method == "eth_call" and params[1] == "0xabc"
            assert params[0]["data"].endswith(auth["nonce"][2:].lower())
            return state["value"]

        monkeypatch.setattr(payments.x402_confirm, "_rpc_call", rpc)
        for ts, value in [(deadline - 1, "0x" + "0" * 64), (deadline + 1, None),
                          (deadline + 1, "0x0"), (deadline + 1, "0x" + "1" * 64)]:
            state.update(time=ts, value=value)
            pending = client.get(url, headers=headers)
            assert "settlement_state_unknown" in pending.text
            assert db.x402_payment_id_get(pid)["pending_watchlist"] == staged
        state["value"] = "0x" + "0" * 64
    recovered = client.get(url, headers=headers)
    assert lookups == [(auth["from"].lower(), auth["nonce"])] * (1 if used else 6)
    if used:
        assert recovered.status_code == 200 and recovered.json() == staged
        assert client.post("/flags/evidence/verify", json=staged).json()["valid"]
        assert "pending_watchlist" not in db.x402_payment_id_get(pid)
        assert client.get(url, headers=headers).content == recovered.content
    else:
        assert recovered.status_code == 402
        assert "watchlist_purchase_not_settled" in recovered.text
        assert staged["signature"] not in recovered.text
        assert db.x402_payment_id_get(pid) is None
        expired = client.get(url, headers=headers)
        assert expired.status_code == 402 and "authorization_expired" in expired.text
        fresh = make_payload(request, cost=request.cost)
        stale = client.get(url, headers={"PAYMENT-SIGNATURE": sig_header(fresh)})
        assert stale.status_code == 409 and "not_charged" in stale.text
    assert len(fac.settle_calls) == 1
    assert [r["transaction"] for r in db.billing_log
            if r.get("status") == "settled_confirmed"] == ([tx] if used else [])
