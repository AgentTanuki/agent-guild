"""Watchlist preview, exact quotes and synthetic purchases over native MCP."""
import asyncio
import json

import pytest
from fastapi.testclient import TestClient
from fastmcp import Client
from starlette.requests import Request
from x402.mcp.types import MCP_PAYMENT_META_KEY, MCP_PAYMENT_RESPONSE_META_KEY

from app import abuse, crypto, main, mcp_server as server, payments, state, watchlist, x402
from app.store import Store
from tests.test_mcp_x402 import _call
from tests.test_payment_identifier import _pid, _with_pid
from tests.test_x402_v2 import FakeFacilitator, PAY_TO, make_payload, sig_header


PREVIEW = "guild_watchlist_preview"
BUY = "guild_watchlist_evidence"


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("GUILD_BILLING_ENFORCED", "1")
    monkeypatch.setenv("GUILD_X402_ENABLED", "1")
    monkeypatch.setenv("GUILD_X402_PAY_TO", PAY_TO)
    monkeypatch.setenv("GUILD_X402_NETWORK", "eip155:84532")
    s = Store(path=str(tmp_path / "guild.json"))
    monkeypatch.setattr(main, "store", s)
    monkeypatch.setattr(state, "store", s)
    monkeypatch.setattr(server, "store", s)
    a, b = [s.register_agent(label, ["sample"], {}) for label in ("A", "B")]
    for issuer, subject in ((a, b), (b, a)):
        s.add_custodial_attestation(issuer, subject, "sample", 1.0, "fixture", "")
    return s


def never(*args, **kwargs):
    raise AssertionError("unexpected charge, issuance or inbox decoration")


def test_tools_are_discoverable_and_preview_is_free(store, monkeypatch):
    async def inventory():
        async with Client(server.mcp) as c:
            return {tool.name: tool for tool in await c.list_tools()}

    tools = asyncio.run(inventory())
    assert tools[PREVIEW].annotations.readOnlyHint
    schema = tools[PREVIEW].inputSchema
    assert not schema.get("required") and set(schema["properties"]) == {"evidence_window"}
    assert schema["properties"]["evidence_window"]["anyOf"][0]["enum"] == ["1d", "7d", "30d", "90d"]
    assert tools[BUY].annotations.readOnlyHint is False
    assert tools[BUY].annotations.idempotentHint is False
    assert tools[BUY].inputSchema["required"] == ["version"]
    assert set(tools[BUY].inputSchema["properties"]) == {"version", "api_key", "x402_payment"}
    monkeypatch.setattr(watchlist, "issue", never)
    monkeypatch.setattr(x402, "_facilitator", never)
    preview = _call(PREVIEW, {}).structured_content
    assert preview["count"] == 2 and "flagged" not in preview and "evidence_age" not in preview
    version = preview["version"]
    preq = payments.signed_watchlist_request(version)
    quoted = _call(BUY, {"version": version})
    assert quoted.is_error
    assert quoted.structured_content["resource"]["url"] == preq.resource_url
    assert quoted.structured_content["accepts"][0]["amount"] == x402.requirements(preq.cost).amount


def test_invalid_version_refused_before_payment(store, monkeypatch):
    monkeypatch.setattr(server, "_serve_paid", never)
    for version in ["", "we1_" + "A" * 64, "wl1_" + "0" * 64, "we1_" + "f" * 64 + "&a=1"]:
        response = _call(BUY, {"version": version})
        assert response.is_error
        assert response.structured_content["error"] == "invalid_watchlist_version"


def test_unavailable_version_cannot_consume_credits_or_settle(store, monkeypatch):
    fac = FakeFacilitator()
    monkeypatch.setattr(x402, "_facilitator", lambda: fac)
    account = store.create_account()
    store.credit(account["key"], 500, reason="test only")
    before = store.get_account(account["key"])["balance"]
    version = "we1_" + "0" * 64
    preq = payments.signed_watchlist_request(version)
    wire = make_payload(preq, cost=preq.cost).model_dump(by_alias=True, exclude_none=True)
    for funding in ({"api_key": account["key"]}, {"x402_payment": wire}):
        response = _call(BUY, {"version": version, **funding})
        assert response.is_error
        assert response.structured_content["billing"] == "not_charged"
        assert response.structured_content["preview"] == PREVIEW
    assert not fac.settle_calls
    assert store.get_account(account["key"])["balance"] == before


@pytest.mark.parametrize("carrier", ["argument", "metadata"])
def test_buy_and_recover_original_signed_pack(store, monkeypatch, carrier):
    fac = FakeFacilitator()
    monkeypatch.setattr(x402, "_facilitator", lambda: fac)
    monkeypatch.setattr(server, "_with_inbox", never)
    version = _call(PREVIEW, {}).structured_content["version"]
    preq = payments.signed_watchlist_request(version)
    payment = _with_pid(make_payload(preq, cost=preq.cost), _pid())
    wire = payment.model_dump(by_alias=True, exclude_none=True)
    args = {"version": version}
    meta = None
    if carrier == "argument":
        args["x402_payment"] = wire
    else:
        meta = {MCP_PAYMENT_META_KEY: wire}
    paid = _call(BUY, args, meta=meta)
    assert not paid.is_error, paid.structured_content
    assert MCP_PAYMENT_RESPONSE_META_KEY in paid.meta
    pack = paid.structured_content
    assert json.loads(paid.content[0].text) == pack
    assert pack["document"]["version"] == version
    assert crypto.verify_jcs(pack["document"], pack["signature"],
                             store.guild_identity()["public_key"])
    monkeypatch.setattr(watchlist, "issue", never)
    monkeypatch.setattr(x402, "_facilitator", never)
    recovered = _call(BUY, args, meta=meta)
    assert not recovered.is_error
    assert recovered.meta["x402/idempotent-replay"] is True
    assert recovered.content[0].text == paid.content[0].text
    http = TestClient(main.app).get("/flags/evidence", params={"version": version},
                                    headers={"PAYMENT-SIGNATURE": sig_header(payment)})
    assert http.status_code == 200 and http.content == paid.content[0].text.encode()
    assert len(fac.settle_calls) == 1
    issued = [e for e in store.events if e["type"] == "signed_watchlist_issued"]
    assert len(issued) == 1 and issued[0]["paid"]
    assert issued[0]["watchlist_id"] == pack["document"]["watchlist_id"]
    assert issued[0]["surface"] == issued[0]["transport"] == "mcp"
    assert issued[0]["key"] == "anon" and not issued[0]["ua"]


def test_credit_success_and_optional_telemetry(store, monkeypatch):
    key = store.create_account()["key"]
    store.credit(key, 500, reason="test only")
    before = store.get_account(key)["balance"]
    version = _call(PREVIEW, {}).structured_content["version"]
    args = {"version": version, "api_key": key}
    original = store.record_event

    def fail_telemetry(actor, kind, **kw):
        if kind == "signed_watchlist_issued":
            raise OSError("synthetic post-charge instrumentation failure")
        return original(actor, kind, **kw)

    monkeypatch.setattr(store, "record_event", fail_telemetry)
    response = _call(BUY, args)
    assert not response.is_error
    assert response.meta["x402/settlement-unit"] == "credits_sandbox"
    assert watchlist.verify(store, response.structured_content)["valid"]
    assert key not in response.content[0].text
    cost = payments.signed_watchlist_request(version).cost
    assert store.get_account(key)["balance"] == before - cost


def test_hosted_quota_stops_issuance_before_charging(store, monkeypatch):
    import fastmcp.server.dependencies as dependencies
    request = Request({"type": "http", "method": "POST", "path": "/mcp",
                       "headers": [], "client": ("203.0.113.42", 4242)})
    monkeypatch.setattr(dependencies, "get_http_request", lambda: request)
    monkeypatch.setenv("GUILD_ABUSE_CONTROLS", "1")
    monkeypatch.setenv("GUILD_RL_EVIDENCE_ISSUE", "0")
    monkeypatch.setattr(watchlist, "issue", never)
    key = store.create_account()["key"]
    store.credit(key, 500, reason="test only")
    before = store.get_account(key)["balance"]
    try:
        response = _call(BUY, {"version": "we1_" + "a" * 64, "api_key": key})
        assert response.is_error
        assert response.structured_content["status"] == 429
        assert response.structured_content["billing"] == "not_charged"
        assert store.get_account(key)["balance"] == before
    finally:
        abuse.reset()
