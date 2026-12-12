"""A preview is a free evidence-coverage check, never permission to pay."""
import asyncio
import json

import pytest
from fastapi.testclient import TestClient
from fastmcp import Client
from x402.mcp.types import MCP_PAYMENT_META_KEY

from app import main, mcp_server, protecteddecision, protectedpreview
from tests.test_protected_payment_decision import _request, _risk, _store

PREVIEW = protectedpreview.ROUTE + "/preview"
COVERAGE = protectedpreview.ROUTE + "/coverage"
TOOL = "guild_x402_protected_preview"


@pytest.fixture
def case(monkeypatch):
    local, agent, wallet = _store(monkeypatch)
    summary = local.provenance_summary

    def published_only(aid, *, refresh):
        assert refresh is False
        return summary(aid)

    monkeypatch.setattr(local, "provenance_summary", published_only)
    monkeypatch.setattr(main, "store", local)
    monkeypatch.setattr(mcp_server, "store", local)
    monkeypatch.setenv("GUILD_BILLING_ENFORCED", "1")
    monkeypatch.setenv("GUILD_X402_ENABLED", "1")
    monkeypatch.setattr(main, "meter", lambda *a, **kw: pytest.fail("metered"))
    monkeypatch.setattr(main.paymentdecision, "issue", lambda *a, **kw: pytest.fail("signed"))
    body = {"payment": _request(wallet.address, "10000000000")["payment"],
            "capability": "code-review", "max_fee_credits": 25000}
    return local, agent, body


def test_coverage_is_not_a_verdict_or_a_charge(case):
    local, agent, body = case
    client = TestClient(main.app)
    schema = client.get(protectedpreview.ROUTE).json()
    assert schema["preview"] == protectedpreview.discovery()
    # An otherwise eligible payee can still fail risk policy. No risk read is sold here.
    local.risk_for = lambda aid: dict(_risk(), risk=99.0)
    result = client.post(PREVIEW, json=body)
    assert result.status_code == 200
    assert "no-store" in result.headers["cache-control"]
    data = result.json()
    assert data["eligible"] and not data["gaps"] and data["cost_credits"] == 0
    assert data["payment"]["pay_to"] == body["payment"]["pay_to"].lower()
    assert data["pricing"] == protecteddecision.quote({"payment": body["payment"]})
    assert data["pricing"]["fee_atomic_usdc"] == "25000000"
    assert data["purchase"]["path"] == protectedpreview.ROUTE
    for key in ("decision", "risk", "agent", "provenance", "proof", "accepts"):
        assert key not in data
    assert not local.billing_log
    event = next(e for e in local.events if e["type"] == protectedpreview.EVENT)
    assert event["result"] == "eligible"
    assert event["surface"] == "http"
    for value in [agent["id"], body["payment"]["pay_to"].lower(),
                  body["payment"]["resource"], "code-review", "25000", "10000000000"]:
        assert value not in json.dumps(event).lower().replace(event["at"].lower(), "")


@pytest.mark.parametrize("change,gap", [
    ("expired", "exact_wallet_not_bound_to_registered_agent"),
    ("revoked", "exact_wallet_not_bound_to_registered_agent"),
    ("corrupt", "exact_wallet_not_bound_to_registered_agent"),
    ("unregistered", "exact_wallet_not_bound_to_registered_agent"),
    ("missing_identity", "exact_wallet_not_bound_to_registered_agent"),
    ("unbound", "exact_wallet_not_bound_to_registered_agent"),
    ("capability", "required_capability_not_advertised"),
    ("routing", "counterparty_endpoint_not_verified_reachable"),
    ("stale", "evidence_depth_below_protected_value_tier"),
    ("risk", "risk_evidence_unavailable"),
    ("budget", "fee_exceeds_limit"),
])
def test_no_offer_for_insufficient_coverage(case, change, gap):
    local, agent, body = case
    cred = next(iter(local.wallet_bindings.values()))
    if change == "expired":
        cred["expires_at"] = "2000-01-01T00:00:00+00:00"
    if change == "revoked":
        local.wallet_binding_status_set(cred["credential_id"], "revoked")
    if change == "corrupt":
        cred["proof"] = "00"
    if change == "unregistered":
        del local.agents[agent["id"]]
    if change == "missing_identity":
        local.identity = None
    if change == "unbound":
        body["payment"]["pay_to"] = "0x" + "23" * 20
    if change == "capability":
        body["capability"] = "nonexistent"
    if change == "routing":
        local.agents[agent["id"]]["reachability"] = None
    if change == "stale":
        local.risk_for = lambda aid: dict(_risk(), staleness={"age_days": 31})
    if change == "risk":
        local.risk_for = lambda aid: None
    if change == "budget":
        local.active_wallet_binding = lambda *args: pytest.fail("budget before lookup")
        body["max_fee_credits"] -= 1
    data = TestClient(main.app).post(PREVIEW, json=body).json()
    assert data["eligible"] is False and gap in data["gaps"]
    assert data["pricing"] is data["purchase"] is None
    assert not local.billing_log
    if change == "missing_identity":
        assert local.identity is None


@pytest.mark.parametrize("bad", [True, None, 2.5, "25000", -1, 10000001])
def test_strict_budget(case, bad):
    local, _, body = case
    body["max_fee_credits"] = bad
    assert TestClient(main.app).post(PREVIEW, json=body).status_code == 422
    assert not local.billing_log


@pytest.mark.parametrize("bad", [
    {"scheme": ""}, {"network": "eip155:84532"}, {"asset": "0x"+"33"*20},
    {"amount": 500}, {"amount": "0"}, {"resource": "https://[invalid"},
    {"resource": "https://agent.example:90000"}, {"resource": "https://u@agent.example"},
    {"resource": "https://agent.example/\n"}, {"signature": "TEST-SIGNATURE"},
])
def test_invalid_targets_cannot_reach_payment(case, bad):
    local, _, body = case
    body["payment"].update(bad)
    response = TestClient(main.app).post(PREVIEW, json=body)
    assert response.status_code == 422
    assert "TEST-SIGNATURE" not in response.text
    assert not local.billing_log


def test_no_checkpoint_creation_when_there_is_no_history(case, monkeypatch):
    local, _, body = case
    from app.store import Store
    # Exercise the real committed-only path with no ledger.
    monkeypatch.setattr(local, "provenance_summary", Store.provenance_summary.__get__(local))
    for method in ("ensure_ledger_backfilled", "publish_checkpoint"):
        monkeypatch.setattr(local, method, lambda: pytest.fail("wrote ledger"))
    data = protectedpreview.preview(local, body, transport="http")
    assert not data["eligible"] and "evidence_depth_below_protected_value_tier" in data["gaps"]


def test_inventory_and_free_usage_remain_separate(case, monkeypatch):
    local, agent, body = case
    monkeypatch.setenv("GUILD_FIRST_PARTY_TOKEN", "test-only-internal")
    client = TestClient(main.app)
    client.post(PREVIEW, json=body, headers={"X-Agent-Guild-First-Party": "test-only-internal"})
    client.post(PREVIEW, json=body)
    assert client.post(PREVIEW, json=body, headers={"Payment-Signature": "test"}).status_code == 422
    report = client.get(COVERAGE).json()
    assert report["unclassified_previews"] == [
        {"tier": "high", "transport": "http", "result": "eligible", "calls": 1}]
    assert report["inventory"]["covered_wallets_excluding_known_guild"]["high"] == 1
    assert agent["id"] not in json.dumps(report)
    assert body["payment"]["pay_to"].lower() not in json.dumps(report).lower()
    local.risk_for = lambda aid: dict(_risk(), staleness={"age_days": 31})
    assert client.get(COVERAGE).json()["inventory"]["covered_wallets_excluding_known_guild"] == {
        "micro": 1, "low": 1, "medium": 0, "high": 0}
    local.agents[agent["id"]]["first_party"] = True
    inventory = client.get(COVERAGE).json()["inventory"]
    assert inventory["known_guild_wallets"] == 1
    assert not any(inventory["covered_wallets_excluding_known_guild"].values())
    monkeypatch.setattr(protectedpreview, "MAX_BINDINGS", 0)
    assert client.get(COVERAGE).json()["inventory"] == {
        "complete": False, "reason": "binding_scan_limit"}


def test_both_mcp_servers_match_http_and_accept_no_payment(case):
    local, _, body = case
    expected = TestClient(main.app).post(PREVIEW, json=body).json()

    async def verify():
        for server in (mcp_server.mcp, mcp_server.payment_safety_mcp):
            async with Client(server) as client:
                result = await client.call_tool(TOOL, body)
                assert result.structured_content == expected
                bad = await client.call_tool(TOOL, body, meta={MCP_PAYMENT_META_KEY: {}},
                                             raise_on_error=False)
                assert bad.is_error
                invalid = await client.call_tool(TOOL, dict(body, max_fee_credits=True),
                                                 raise_on_error=False)
                assert invalid.is_error
    asyncio.run(verify())
    assert not local.billing_log
    assert sum(e["surface"] == "mcp" for e in local.events
               if e["type"] == protectedpreview.EVENT) == 2
