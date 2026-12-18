"""A shortlist with no candidates is free over both MCP tools."""
import copy
import json

import pytest
from fastapi.testclient import TestClient
from x402.mcp.types import MCP_PAYMENT_META_KEY, MCP_PAYMENT_RESPONSE_META_KEY
from x402.schemas import SettleResponse

from app import main, mcp_server, payments, x402
from tests.test_empty_search import search_store
from tests.test_mcp_x402 import _call
from tests.test_payment_identifier import _pid, _with_pid
from tests.test_payment_recovery_no_identifier import (
    _anchor, _confirm_ok, fac, mainnet_store,
)
from tests.test_x402_v2 import FakeFacilitator, make_payload, sig_header

CAP = "paid-task"
TOOLS = ("guild_search", "guild_best_agent")


def request_for(tool, minimum=0.0):
    return payments.search_request(CAP, 10 if tool == "guild_search" else 1, minimum)


def wire(payload):
    return payload.model_dump(by_alias=True, exclude_none=True)


def use_store(s, monkeypatch):
    monkeypatch.setattr(mcp_server, "store", s)
    return s


def assert_free(r, tool):
    expected = [] if tool == "guild_search" else None
    assert not r.is_error
    assert json.loads(r.content[0].text) == expected
    assert r.structured_content == {"result": expected}
    assert r.meta["io.agent-guild/cost-credits"] == 0
    assert not any(k.startswith("x402/") for k in r.meta)


@pytest.mark.parametrize("tool", TOOLS)
@pytest.mark.parametrize("source", ["none", "key", "argument", "meta", "both"])
@pytest.mark.parametrize("filtered", [False, True])
def test_empty_shortlist_is_free(search_store, monkeypatch, tool, source, filtered):
    s = use_store(search_store, monkeypatch)
    facilitator = FakeFacilitator()
    monkeypatch.setattr(x402, "_facilitator", lambda: facilitator)
    if filtered:
        s.register_agent("Below minimum", [CAP], {})
    minimum = 100.0 if filtered else 0.0
    args = {"capability": CAP, "min_trust": minimum}
    payload = wire(_with_pid(make_payload(request_for(tool, minimum)), _pid()))
    account = s.create_account()
    before = account["balance"]
    if source == "key":
        args["api_key"] = account["key"]
    if source in ("argument", "both"):
        args["x402_payment"] = payload
    meta = {MCP_PAYMENT_META_KEY: payload} if source in ("meta", "both") else None
    r = _call(tool, args, meta=meta)
    assert facilitator.verify_calls == facilitator.settle_calls == []
    assert not s.x402_payment_ids
    assert s.get_account(account["key"])["balance"] == before
    assert_free(r, tool)
    assert any(e["type"] == "capability_demand" for e in s.events)
    misses = [e for e in s.events if e["type"] == "search_empty"]
    assert len(misses) == 1
    assert misses[0]["price_credits"] == 0 and not misses[0]["paid"]
    assert misses[0]["transport"] == "mcp" and misses[0]["capability"] == CAP
    assert not any(e["type"] in ("best_agent_served", "paid_offer_shown")
                   for e in s.events)


@pytest.mark.parametrize("tool", TOOLS)
def test_charge_only_for_the_exact_nonempty_result(search_store, monkeypatch, tool):
    s = use_store(search_store, monkeypatch)
    s.register_agent("Local supplier", [CAP], {})
    args = {"capability": CAP}
    quote = _call(tool, args)
    req = request_for(tool)
    assert quote.is_error and quote.structured_content["resource"]["url"] == req.resource_url
    account = s.create_account()
    before = account["balance"]
    authorize = payments.authorize

    def change_after_authorization(*args, **kwargs):
        auth = authorize(*args, **kwargs)
        monkeypatch.setattr(s, "agents", {})
        return auth

    monkeypatch.setattr(payments, "authorize", change_after_authorization)
    r = _call(tool, dict(args, api_key=account["key"]))
    assert not r.is_error and r.meta["x402/settlement-unit"] == "credits_sandbox"
    result = r.structured_content
    item = result["result"][0] if tool == "guild_search" else result
    assert item["name"] == "Local supplier"
    assert s.get_account(account["key"])["balance"] == before - req.cost
    assert sum(e["type"] == "best_agent_served" for e in s.events) == 1
    assert_free(_call(tool, dict(args, api_key=account["key"])), tool)
    assert s.get_account(account["key"])["balance"] == before - req.cost


@pytest.mark.parametrize("tool", TOOLS)
@pytest.mark.parametrize("with_id", [False, True])
def test_recover_before_reranking(mainnet_store, fac, monkeypatch, tool, with_id):
    s = use_store(mainnet_store(), monkeypatch)
    _anchor(monkeypatch)
    _confirm_ok(monkeypatch)
    s.register_agent("Prior result", [CAP], {})
    payload = make_payload(request_for(tool))
    if with_id:
        payload = _with_pid(payload, _pid())
    args = {"capability": CAP}
    first = _call(tool, dict(args, x402_payment=wire(payload)))
    assert not first.is_error and "Prior result" in first.content[0].text
    assert first.meta[MCP_PAYMENT_RESPONSE_META_KEY]["success"]
    monkeypatch.setattr(s, "agents", {})
    monkeypatch.setattr(x402.time, "time",
                        lambda: float(payload.payload["authorization"]["validBefore"]) + 3600)
    monkeypatch.setattr(mcp_server, "_rank", lambda *a: pytest.fail("reranked on recovery"))
    retry = _call(tool, args, meta={MCP_PAYMENT_META_KEY: wire(payload)})
    assert not retry.is_error and retry.content == first.content
    assert retry.structured_content == first.structured_content
    assert retry.meta["x402/idempotent-replay"] is True
    restored = SettleResponse.model_validate(retry.meta[MCP_PAYMENT_RESPONSE_META_KEY])
    assert restored.model_dump(by_alias=True, exclude_none=True) == first.meta[MCP_PAYMENT_RESPONSE_META_KEY]
    assert len(fac.settle_calls) == 1
    assert sum(e["type"] == "best_agent_served" for e in s.events) == 1
    assert not any(e["type"] == "search_empty" for e in s.events)


@pytest.mark.parametrize("fields", [
    {"limit": 0}, {"limit": -1}, {"limit": 201},
    {"min_trust": -1.0}, {"min_trust": 101.0},
])
def test_invalid_filters_do_not_create_a_payment_offer(search_store, monkeypatch, fields):
    s = use_store(search_store, monkeypatch)
    s.register_agent("Local supplier", [CAP], {})
    account = s.create_account()
    before = account["balance"]
    r = _call("guild_search", dict(capability=CAP, api_key=account["key"], **fields))
    assert r.is_error and r.structured_content["error"] == "invalid_search_filters"
    assert not r.structured_content.get("accepts")
    assert s.get_account(account["key"])["balance"] == before


@pytest.mark.parametrize("tool", TOOLS)
def test_invalid_or_conflicting_carriers_never_trigger_a_quote(search_store, monkeypatch, tool):
    s = use_store(search_store, monkeypatch)
    facilitator = FakeFacilitator()
    monkeypatch.setattr(x402, "_facilitator", lambda: facilitator)
    a, b = (wire(make_payload(request_for(tool))) for _ in range(2))
    for extra, meta in [("invalid-test", None), (a, {MCP_PAYMENT_META_KEY: b})]:
        result = _call(tool, {"capability": CAP, "x402_payment": extra}, meta=meta)
        assert result.is_error and result.structured_content["error"] == "x402_payment_invalid"
        assert "accepts" not in result.structured_content
    assert not s.x402_payment_ids
    assert facilitator.settle_calls == facilitator.verify_calls == []
    assert not any(e["type"] in ("best_agent_served", "paid_offer_shown") for e in s.events)


@pytest.mark.parametrize("status", ["reserved", "settling", "settled_unconfirmed", "settled"])
@pytest.mark.parametrize("tool", TOOLS)
def test_pending_purchase_cannot_be_replaced_by_free_empty_search(
        search_store, monkeypatch, status, tool):
    s = use_store(search_store, monkeypatch)
    f = FakeFacilitator()
    monkeypatch.setattr(x402, "_facilitator", lambda: f)
    pid = _pid()
    req = request_for(tool)
    payload = _with_pid(make_payload(req), pid)
    s.x402_payment_id_reserve(pid, payer=payload.payload["authorization"]["from"].lower(),
                              resource=req.resource_url, operation=req.operation,
                              request_hash=req.request_hash,
                              payload_fingerprint=payments._payload_fingerprint(payload))
    s.x402_payment_id_transition(pid, status)
    r = _call(tool, {"capability": CAP, "x402_payment": wire(payload)})
    assert r.is_error and r.structured_content["reason"] == "payment_identifier_in_flight"
    assert "accepts" not in r.structured_content
    url = "/search?capability=" + CAP + "&limit=" + ("1" if tool == "guild_best_agent" else "10")
    response = TestClient(main.app).get(url, headers={"PAYMENT-SIGNATURE": sig_header(payload)})
    assert response.status_code == 409
    assert response.json()["reason"] == "payment_identifier_in_flight"
    assert "PAYMENT-REQUIRED" not in response.headers
    assert s.x402_payment_id_get(pid)["status"] == status
    assert f.verify_calls == f.settle_calls == []
    assert not any(e["type"] in ("best_agent_served", "search_empty", "paid_offer_shown")
                   for e in s.events)


@pytest.mark.parametrize("broken", [
    "missing", "malformed", "transaction", "result_sha256", "extensions",
])
def test_damaged_saved_receipt_never_invents_success(search_store, monkeypatch, broken):
    s = use_store(search_store, monkeypatch)
    f = FakeFacilitator()
    monkeypatch.setattr(x402, "_facilitator", lambda: f)
    s.register_agent("Original supplier", [CAP], {})
    pid = _pid()
    req = request_for("guild_search")
    payload = _with_pid(make_payload(req), pid)
    args = {"capability": CAP, "x402_payment": wire(payload)}
    first = _call("guild_search", args)
    assert not first.is_error
    damaged = copy.deepcopy(s.x402_payment_id_get(pid))
    if broken == "malformed":
        damaged["settle_header"] = "wrong"
    elif broken == "missing":
        damaged.pop("settle_header")
    elif broken == "transaction":
        damaged["settlement"]["transaction"] = "different"
    elif broken == "result_sha256":
        damaged["result_sha256"] = "0" * 64
    else:
        damaged["settle_extensions"] = {}
    monkeypatch.setattr(s, "x402_payment_id_get", lambda _pid: damaged)
    retry = _call("guild_search", args)
    assert not retry.is_error and retry.content == first.content
    assert retry.meta["x402/idempotent-replay"]
    assert retry.meta["io.agent-guild/receipt-unavailable"]
    assert MCP_PAYMENT_RESPONSE_META_KEY not in retry.meta
    assert len(f.settle_calls) == 1


@pytest.mark.parametrize("tool", TOOLS)
def test_free_if_supplier_leaves_after_quote(search_store, monkeypatch, tool):
    s = use_store(search_store, monkeypatch)
    f = FakeFacilitator()
    monkeypatch.setattr(x402, "_facilitator", lambda: f)
    s.register_agent("Departing supplier", [CAP], {})
    req = request_for(tool)
    quote = _call(tool, {"capability": CAP})
    assert quote.is_error and quote.structured_content["resource"]["url"] == req.resource_url
    payment = wire(_with_pid(make_payload(req), _pid()))
    monkeypatch.setattr(s, "agents", {})
    assert_free(_call(tool, {"capability": CAP}, meta={MCP_PAYMENT_META_KEY: payment}), tool)
    assert not s.x402_payment_ids
    assert f.verify_calls == f.settle_calls == []
