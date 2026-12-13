"""A paid list may reveal a matching quote. It never buys the second result."""
from pathlib import Path

from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator

from app import main, payments, watchlist, x402
from tests.test_payment_recovery_no_identifier import _anchor, fac, mainnet_store
from tests.test_x402_cdp_settlement import _receipt, _serve_receipt
from tests.test_payment_identifier import _pid, _with_pid
from tests.test_watchlist_evidence import buyer, ring
from tests.test_x402_v2 import make_payload, sig_header


def test_default_result_quotes_same_snapshot_then_refuses_stale_purchase(buyer, monkeypatch):
    client, db, fac = buyer
    a, b = ring(db)
    req = payments.flags_request()
    payment = _with_pid(make_payload(req, cost=req.cost), _pid())
    headers = {"PAYMENT-SIGNATURE": sig_header(payment)}
    r = client.get("/flags", headers=headers)
    assert r.status_code == 200 and r.headers["cache-control"] == "private, no-store"
    result = r.json()
    next_offer = result["signed_evidence"]
    schema = x402.bazaar_extension(req)["info"]["output"]["schema"]
    Draft202012Validator(schema).validate(result)
    preview = client.get("/flags/preview").json()
    assert next_offer["optional"] is True
    recorded = [e for e in db.events if e["type"] == "watchlist_snapshot"]
    assert len(recorded) == 1 and recorded[0]["offered_signed_version"] == preview["version"]
    assert recorded[0]["settlement_tx"] and recorded[0]["settlement_network"]
    assert next_offer["applies_to"] == result["watchlist_id"] == preview["watchlist_id"]
    assert next_offer["coverage"] == preview["coverage"]
    assert next_offer["version"] == preview["version"]
    assert next_offer["mcp"] == {"tool": "guild_watchlist_evidence",
                                 "arguments": {"version": preview["version"]}}
    offer = payments.signed_watchlist_request(preview["version"])
    assert next_offer["cost_credits"] == offer.cost
    assert next_offer["quote"] == {"method": "GET", "url": offer.resource_url}
    assert not any(k in next_offer for k in ("context", "document", "signature"))
    quote = client.get(offer.resource_url)
    assert quote.status_code == 402 and quote.json()["resource"]["url"] == offer.resource_url
    assert len(fac.settle_calls) == 1
    db.add_custodial_attestation(a, b, "example", 1.0, "other", "")
    replay = client.get("/flags", headers=headers)
    assert replay.content == r.content and replay.headers["cache-control"] == "private, no-store"
    stale = _with_pid(make_payload(offer, cost=offer.cost), _pid())
    denied = client.get(offer.resource_url, headers={"PAYMENT-SIGNATURE": sig_header(stale)})
    assert denied.status_code == 409 and "not_charged" in denied.text
    assert len(fac.settle_calls) == 1


def test_custom_empty_and_first_party_only_lists_do_not_offer_signed_match(buyer):
    client, db, _ = buyer
    key = client.post("/billing/trial").json()["key"]
    headers = {"X-API-Key": key}
    assert "signed_evidence" not in client.get("/flags", headers=headers).json()
    a, b = ring(db)
    custom = client.get("/flags?min_suspicion=0.2", headers=headers).json()
    assert custom["count"] and "signed_evidence" not in custom
    for item in (a, b):
        db.agents[item["id"]]["first_party"] = True
    assert "signed_evidence" not in client.get("/flags", headers=headers).json()


def test_secondary_metadata_failure_cannot_break_list_delivery(buyer, monkeypatch):
    client, db, _ = buyer
    ring(db)
    key = client.post("/billing/trial").json()["key"]

    def broken(*args, **kwargs):
        raise RuntimeError("cannot prepare optional metadata")

    monkeypatch.setattr(watchlist, "_material", broken)
    r = client.get("/flags", headers={"X-API-Key": key})
    assert r.status_code == 200 and r.json()["count"] == 2
    assert "signed_evidence" not in r.json()


def test_recovery_source_is_free_and_the_optional_watch_is_separate(buyer, monkeypatch):
    monkeypatch.setenv("GUILD_REPORT_CACHE_TTL_S", "0")
    client, db, fac = buyer
    guide = client.get("/.well-known/agent-guild.json").json()["local_payment_recovery"]
    manifest = client.get("/.well-known/x402").json()
    assert guide == manifest["local_payment_recovery"]
    url = guide["python_source"]
    assert guide["cost_credits"] == 0 and url not in manifest["resources"]
    text = client.get("/llms.txt").text
    assert "/sdk/agentguild_recovery.py" in text and "--locate" in text
    served = client.get(url)
    assert served.status_code == 200 and served.headers["content-type"].startswith("text/plain")
    assert served.content == (Path(__file__).resolve().parents[3] /
                              "sdk" / "agentguild_recovery.py").read_bytes()
    assert not fac.settle_calls and not db.demand_watches
    interest = guide["optional_demand_watch"]
    assert interest["path"] == "/demand/watch"
    assert client.post(interest["path"], json=interest["body"]).status_code == 401
    agent = client.post("/agents/register", json={
        "name": "test-buyer", "capabilities": ["sample"]}).json()
    for _ in range(2):
        reply = client.post(interest["path"], json=interest["body"],
                            headers={"X-API-Key": agent["api_key"]})
        assert reply.status_code == 200 and reply.json()["watching"] == interest["body"]["capability"]
    db.add_demand_watch(agent["id"], "unrelated")
    internal = db.register_agent("test-house", ["example"], {})
    db.agents[internal["id"]]["first_party"] = True
    db.add_demand_watch(internal["id"], interest["body"]["capability"])
    summary = client.get("/commercial").json()["supporting_never_sufficient"]["reconciliation_interest"]
    assert summary["registered_watchers"] == 2 and summary["known_guild_watchers"] == 1
    assert agent["id"] not in str(summary) and not fac.settle_calls
    scoped = client.get("/commercial?operation=fraud_check").json()
    assert "reconciliation_interest" not in scoped["supporting_never_sufficient"]
    assert "watchlist_offer_activity" not in scoped["revenue_first"]


def test_simulated_offer_to_purchase_survives_reload(mainnet_store, fac, monkeypatch):
    """Mock both chain reads and settlement. Exercise the real HTTP event path."""
    monkeypatch.setenv("GUILD_REPORT_CACHE_TTL_S", "0")
    monkeypatch.delenv("GUILD_X402_FIRST_PARTY_PAYERS", raising=False)
    db = mainnet_store()
    monkeypatch.setattr(main, "store", db)
    _anchor(monkeypatch)
    ring(db)
    client = TestClient(main.app)

    def buy(request):
        _serve_receipt(monkeypatch, _receipt(amount=request.cost * x402.ATOMIC_PER_CREDIT))
        payment = _with_pid(make_payload(request, cost=request.cost), _pid())
        headers = {"PAYMENT-SIGNATURE": sig_header(payment)}
        result = client.get(request.resource_url, headers=headers)
        assert result.status_code == 200
        assert client.get(request.resource_url, headers=headers).content == result.content
        return result.json()

    def counts():
        report = client.get("/commercial").json()["revenue_first"]["watchlist_offer_activity"]
        return (report["offered_transactions"], report["offered_wallets"],
                report["wallets_with_later_matching_purchase_within_7_days"])

    basic = buy(payments.flags_request())
    assert counts() == (1, 1, 0)
    version = basic["signed_evidence"]["version"]
    assert buy(payments.signed_watchlist_request(version))["document"]["version"] == version
    monkeypatch.setattr(main, "store", mainnet_store())
    assert counts() == (1, 1, 1)
    assert len(fac.settle_calls) == 2
