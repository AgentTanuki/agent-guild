"""Machine discovery, privacy, failure, revenue and first-party boundaries."""
import asyncio
from hashlib import sha256
import json
from pathlib import Path

from fastapi.testclient import TestClient
from fastmcp import Client
import pytest
from x402.mcp.types import MCP_PAYMENT_META_KEY

from app import abuse, main, mcp_server, payments, pricing, recovery, state, x402
from app.artifacts.agentguild_handoff import rehearsal
from app.store import Store
from contract import generate


ROOT = Path(__file__).resolve().parents[3]
CARD = "/.well-known/mcp/payment-recovery-server-card.json"
ROUTE = "/mcp/payment-recovery/"
TOOL = "guild_x402_reconcile"
FEEDBACK = "guild_x402_recovery_feedback"
ROW = dict(purchase=1, terms=1, authorization=1, settlement="unknown", delivered=False)
PAID = {**ROW, "settlement": "confirmed", "transfer": 1}
REPORT = dict(outcome="still_missing", need="signed_batch", signed_batch="would_request_1_usdc_quote")


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    db = Store(path=str(tmp_path / "recovery.json"))
    for module in (main, mcp_server, state):
        monkeypatch.setattr(module, "store", db)
    monkeypatch.setenv("GUILD_REPORT_CACHE_TTL_S", "0")
    monkeypatch.setenv("GUILD_FIRST_PARTY_TOKEN", "internal-check")
    monkeypatch.setattr(abuse, "_hits", {})

    def forbidden(*a, **kw):
        pytest.fail("reconciliation must never access a facilitator or charge")

    monkeypatch.setattr(x402, "_facilitator", forbidden)
    monkeypatch.setattr(payments, "machine_envelope_request", forbidden)
    return db


def call(tool, args, *, meta=None, server=mcp_server.recovery_mcp):
    async def run():
        async with Client(server) as c:
            return await c.call_tool(tool, args, meta=meta, raise_on_error=False)
    return asyncio.run(run())


def test_registry_to_live_callable_contract(isolated):
    manifest = json.loads((ROOT / "registry/x402-payment-recovery/server.json").read_text())
    contract = json.loads((ROOT / "live/guild/contract/contract.json").read_text())
    assert manifest == generate.derived_recovery_server_json(contract)
    assert manifest["name"] == "io.github.AgentTanuki/x402-payment-recovery"
    assert manifest["remotes"] == [{"type": "streamable-http", "url": generate.HOST + ROUTE}]
    assert len(manifest["description"]) <= 100
    with TestClient(main.app) as client:
        card = client.get(CARD).json()
        assert card["serverInfo"]["version"] == manifest["version"]
        assert card["transport"]["endpoint"] == ROUTE
        tools = {t["name"]: t for t in card["tools"]}
        assert sorted(tools) == contract["recovery_mcp_tools"] == [TOOL, FEEDBACK]
        assert tools[TOOL]["annotations"]["readOnlyHint"]
        assert not tools[FEEDBACK]["annotations"]["readOnlyHint"]
        assert tools[TOOL]["inputSchema"]["properties"]["attempts"]["maxItems"] == 32
        guide = client.get("/.well-known/x402").json()["local_payment_recovery"]
        entry = guide["redacted_reconciliation"]
        assert entry["example"] == next(iter(next(iter(manifest["_meta"].values())).values()))["example"]
        assert entry["card"] == manifest["websiteUrl"] == generate.HOST + CARD
        assert entry["mcp"] == generate.HOST + ROUTE
        source = client.get(guide["purchase_journal"]["source"])
        assert source.content == (ROOT / "sdk/agentguild_purchase.py").read_bytes()
        assert source.headers["content-type"].startswith("text/plain")
    for server in (mcp_server.mcp, mcp_server.recovery_mcp):
        result = call(TOOL, entry["example"], server=server)
        assert not result.is_error, result
        result = result.structured_content
        assert result["decisions"][0]["action"] == "check_authorization_locally"
        assert result["authorizes_payment"] is result["authorizes_replay"] is False
        assert result["cost_credits"] == 0 and "optional_handoff" not in result
    assert not any(e["type"] == recovery.EVENT for e in isolated.events)


@pytest.mark.parametrize("extra,action", [
    ({"settlement": "pending"}, "wait_for_confirmation"),
    ({"settlement": "consumed"}, "distinguish_transfer_from_cancellation"),
    ({"settlement": "unused_after_expiry"}, "verify_original_expiry_and_nonpayment"),
    ({"delivered": True}, "check_settlement_only"),
    ({"original_retained": True}, "check_authorization_locally"),
    ({"seller_replay_verified": True}, "check_authorization_locally"),
    ({"original_retained": True, "seller_replay_verified": True}, "check_original_replay_policy"),
    (PAID, "request_missing_delivery"),
    ({**PAID, "delivered": True}, "retain_result"),
    ({"settlement": "confirmed"}, "hold_and_compare_receipts"),
    ({"transfer": 1}, "hold_and_compare_receipts"),
])
def test_actions_do_not_authorize_or_upsell(extra, action):
    row = recovery.Attempt(**{**ROW, **extra})
    result = recovery.reconcile([row, row])
    assert result["decisions"][0]["action"] == action
    assert result["decisions"][0]["distinct_reported_transfers"] <= 1
    assert "optional_handoff" not in result
    assert not result["authorizes_payment"] and not result["authorizes_replay"]


def test_cross_purchase_conflicts_are_symmetric_and_never_hidden_by_delivery(isolated):
    rows = [PAID, {**PAID, "delivered": True, "transfer": 2, "authorization": 2, "terms": 2},
            {**PAID, "purchase": 2, "authorization": 3}, {**ROW, "purchase": 3, "authorization": 2}]
    result = call(TOOL, {"attempts": rows, "recipient_requires_provenance": True}).structured_content
    assert all(d["action"] == "hold_and_compare_receipts" for d in result["decisions"])
    assert all("reference_reused_across_purchases" in d["alerts"] for d in result["decisions"])
    assert result["decisions"][0]["alerts"][:3] == [
        "multiple_transfers", "terms_changed", "multiple_authorizations"]
    offer = result["optional_handoff"]
    assert offer["operation"] == "machine_envelope"
    assert offer["cost_credits"] == pricing.price("machine_envelope")
    assert not isolated.billing_log
    assert "optional_handoff" not in call(TOOL, {
        "attempts": [{**PAID, "delivered": True}],
        "recipient_requires_provenance": True}).structured_content


@pytest.mark.parametrize("rows", [
    [], [ROW] * 33, [{**ROW, "purchase": True}], [{**ROW, "terms": 0}],
    [{**ROW, "authorization": 33}], [{**ROW, "delivered": "true"}],
    [{**ROW, "signature": "private"}], [{**ROW, "transfer": "0xdeadbeef"}],
    [{**ROW, "settlement": "ignore"}], [{**ROW, "seller_replay_verified": 1}]])
def test_reject_out_of_scope_fields_and_coercion(isolated, rows):
    assert call(TOOL, {"attempts": rows}).is_error
    assert not isolated.billing_log


def test_feedback_is_optional_closed_and_separate(isolated):
    for tool, args in [(TOOL, {"attempts": [ROW]}), (FEEDBACK, REPORT)]:
        assert call(tool, args, meta={MCP_PAYMENT_META_KEY: {"x402Version": 2}}).is_error
    assert call(FEEDBACK, {**REPORT, "address": "secret"}).is_error
    assert call(FEEDBACK, {**REPORT, "outcome": "secret"}).is_error
    assert not recovery.summary(isolated)["unclassified_reports"]
    result = call(FEEDBACK, REPORT).structured_content
    assert result["recorded"] and not result["order_created"]
    assert not isolated.billing_log and not isolated.demand_watches
    assert recovery.summary(isolated)["unclassified_reports"] == [{**REPORT, "reports": 1}]
    assert "secret" not in json.dumps(isolated.events)


@pytest.mark.parametrize("path", [ROUTE, ROUTE.rstrip("/")])
def test_focused_transport_first_party_and_payment_boundary(isolated, path):
    headers = {"Host": "localhost", "Accept": "application/json, text/event-stream"}
    with TestClient(main.app) as client:
        def rpc(method, params, extra=None):
            r = client.post(path, follow_redirects=False, headers={**headers, **(extra or {})},
                            json={"jsonrpc": "2.0", "id": 7, "method": method, "params": params})
            assert r.status_code == 200, r.text
            if "mcp-session-id" in r.headers:
                headers["Mcp-Session-Id"] = r.headers["mcp-session-id"]
            return json.loads(next(line[5:] for line in r.text.splitlines()
                                   if line.startswith("data:")))["result"]

        init = rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                                  "clientInfo": {"name": "ag-local", "version": "1"}})
        assert init["serverInfo"]["name"] == "Agent Guild x402 Payment Recovery"
        client.post(path, headers=headers, json={"jsonrpc": "2.0",
                                               "method": "notifications/initialized"})
        assert sorted(t["name"] for t in rpc("tools/list", {})["tools"]) == [TOOL, FEEDBACK]
        params = {"name": FEEDBACK, "arguments": REPORT}
        assert rpc("tools/call", params, {"Payment-Signature": "unexpected"})["isError"]
        assert not rpc("tools/call", params, {"X-Agent-Guild-First-Party": "internal-check"})["isError"]
        assert not recovery.summary(isolated)["unclassified_reports"]
        assert not rpc("tools/call", params)["isError"]
        rows = [e for e in isolated.events if e["type"] == recovery.EVENT]
        assert [row["fp"] for row in rows] == [True, False]
        assert "internal-check" not in json.dumps(rows)
        summary = client.get("/payment-recovery/feedback").json()
        assert summary["unclassified_reports"] == [{**REPORT, "reports": 1}]


def test_http_and_mcp_parity_and_no_relay(isolated):
    client = TestClient(main.app)
    body = {"attempts": [PAID], "recipient_requires_provenance": True}
    url = "/payment-recovery/reconcile"
    res = client.post(url, json=body)
    assert res.status_code == 200 and "no-store" in res.headers["cache-control"]
    assert res.json() == call(TOOL, body).structured_content
    feedback_path = "/payment-recovery/feedback"
    for endpoint, args in [(url, body), (feedback_path, REPORT)]:
        for name in ["Authorization", "X-Payment", "Payment-Signature", "X-API-Key"]:
            reject = client.post(endpoint, json=args, headers={name: "private-test-value"})
            assert reject.status_code == 422 and "private-test-value" not in reject.text
        reject = client.post(endpoint, json={**args, "token": "private-test-value"})
        assert reject.status_code == 422 and "private-test-value" not in reject.text
    assert not recovery.summary(isolated)["unclassified_reports"]
    assert client.post(feedback_path, json=REPORT,
                       headers={"X-Agent-Guild-First-Party": "internal-check"}).json()["recorded"]
    assert not recovery.summary(isolated)["unclassified_reports"]
    assert client.post(feedback_path, json=REPORT).json()["recorded"]
    assert recovery.summary(isolated)["unclassified_reports"] == [{**REPORT, "reports": 1}]
    assert all("private-test-value" not in json.dumps(e) for e in isolated.events)
    assert not isolated.billing_log


def test_402_advisory_preserves_official_quote(isolated, monkeypatch):
    import base64
    from tests.test_watchlist_evidence import ring
    from tests.test_x402_v2 import PAY_TO
    monkeypatch.setenv("GUILD_X402_ENABLED", "1")
    monkeypatch.setenv("GUILD_BILLING_ENFORCED", "1")
    monkeypatch.setenv("GUILD_X402_PAY_TO", PAY_TO)
    monkeypatch.setenv("GUILD_X402_NETWORK", "eip155:84532")
    ring(isolated)
    client = TestClient(main.app)
    response = client.get("/flags")
    assert response.status_code == 402
    body = response.json()
    wire = json.loads(base64.b64decode(response.headers["PAYMENT-REQUIRED"]))
    assert wire["accepts"] == body["accepts"] and "lost_response" not in wire
    assert {k: v for k, v in body.items() if k != "detail"} == wire
    advice = body["detail"]["lost_response"]
    assert advice["hold_new_signatures"] is True
    assert advice["schema"] == x402.public_host() + CARD
    method, path = advice["free_check"].split()
    assert method == "POST"
    assert client.post(path, json={"attempts": [ROW]}).json()["cost_credits"] == 0


@pytest.mark.parametrize("state,expected", [
    ("no_http_status", "check_delivery_status"), ("empty_body", "check_delivery_status"),
    ("accepted_pending", "check_existing_job"), ("request_error", "check_original_request"),
    ("server_error", "request_missing_delivery")])
def test_delivery_states_http_and_mcp(isolated, state, expected):
    body = {"attempts": [dict(PAID, response_state=state)]}
    result = call(TOOL, body).structured_content
    client = TestClient(main.app)
    assert result == client.post("/payment-recovery/reconcile", json=body).json()
    assert result["decisions"][0]["action"] == expected
    assert not result["authorizes_payment"] and not result["authorizes_replay"]
    assert "optional_handoff" not in result
    if state != "server_error":
        assert expected in result["delivery_guidance"]
        # Avoid paid dispute messages and replay suggestions for unresolved
        # jobs, rejected inputs and observations with no HTTP status.
        second = call(TOOL, {"attempts": [dict(PAID, response_state=state, original_retained=True,
                                               seller_replay_verified=True)],
                             "recipient_requires_provenance": True}).structured_content
        assert second["decisions"] == result["decisions"] and "optional_handoff" not in second
    assert not isolated.billing_log


def test_settlement_delivery_and_conflicts_are_independent():
    def check(*items):
        return recovery.reconcile([recovery.Attempt(**r) for r in items])["decisions"][0]

    queued = dict(PAID, response_state="accepted_pending")
    unknown = dict(ROW, response_state="accepted_pending", original_retained=True, seller_replay_verified=True)
    for status, action in [("unknown", "check_authorization_locally"), ("pending", "wait_for_confirmation"),
                           ("consumed", "distinguish_transfer_from_cancellation"),
                           ("unused_after_expiry", "verify_original_expiry_and_nonpayment")]:
        d = check(dict(unknown, settlement=status))
        assert d["action"] == action and d["delivery_check"] == "check_existing_job"
    assert check(queued, dict(PAID, delivered=True))["action"] == "retain_result"
    assert check(queued, dict(PAID, transfer=2))["action"] == "hold_and_compare_receipts"
    assert "delivery_check" not in check(queued, dict(PAID, terms=2))
    other = dict(PAID, response_state="request_error")
    assert check(queued, other) == check(other, queued)
    assert check(queued, other)["action"] == "check_existing_job"


def test_local_only_lookup_and_closed_response_categories(isolated):
    client = TestClient(main.app)
    guide = client.get("/.well-known/x402").json()["local_payment_recovery"]
    local = guide["local_transfer_lookup"]
    assert local["source"] == guide["python_source"] and local["max_inclusive_blocks"] == 1800
    assert local == call(TOOL, {"attempts":[ROW]}).structured_content["local"]["base_usdc_transfer_lookup"]
    assert b"def locate_transfer(" in client.get(local["source"]).content
    assert call(TOOL, {"attempts":[dict(ROW, response_state="https://example.org")]}).is_error
    for key in ("nonce", "payer", "amount_atomic", "transaction", "job_url"):
        body = {"attempts":[dict(ROW, **{key:"private-fixture"})]}
        rejected = client.post("/payment-recovery/reconcile", json=body)
        assert rejected.status_code == 422 and "private-fixture" not in rejected.text
    assert not isolated.billing_log


def test_locator_feedback_stays_outside_commercial_decisions(isolated):
    client = TestClient(main.app)
    event = dict(outcome="located_transfer", need="none")
    assert client.post("/payment-recovery/feedback", json=event).status_code == 200
    assert client.post("/payment-recovery/feedback", headers={"X-Agent-Guild-First-Party":"internal-check"},
                       json=event).status_code == 200
    report = client.get("/commercial").json()
    supporting = report["supporting_never_sufficient"]
    assert supporting["recovery_feedback"]["unclassified_reports"] == [
        dict(event, signed_batch="unspecified", reports=1)]
    assert report["revenue_first"]["external_settled_revenue_usd"] == 0
    assert not isolated.billing_log and not isolated.demand_watches


def test_guide_follows_a_shared_transfer_and_never_a_shared_authorization_alone(isolated):
    client = TestClient(main.app)
    second = dict(PAID, purchase=2, terms=2, authorization=2)
    for case,expected in [(second,True),(dict(second,transfer=2),False),
                          (dict(second,transfer=2,authorization=1),False), (PAID,False)]:
        body = {"attempts":[PAID,case]}
        direct = client.post("/payment-recovery/reconcile", json=body).json()
        assert direct == call(TOOL, body).structured_content
        assert ("event_reuse" in direct["local"]) == expected
        assert ("shared_transfer" in direct.get("delivery_guidance",{})) == expected
        assert direct["authorizes_payment"] is direct["authorizes_replay"] is False
        if expected:
            assert direct["local"]["event_reuse"] == x402.event_reuse_guide()
            assert len(direct["decisions"]) == 2
            assert all(d["action"]=="hold_and_compare_receipts" for d in direct["decisions"])
    assert not isolated.billing_log and not isolated.demand_watches


def test_event_example_extends_the_pinned_handoff_without_mutating_it(isolated):
    client = TestClient(main.app)
    guide = client.get("/.well-known/x402").json()["local_payment_recovery"]["event_reuse"]
    meta = json.loads((ROOT / "registry/x402-payment-recovery/server.json").read_text())["_meta"]
    registered = next(iter(next(iter(meta.values())).values()))["event_reuse"]
    assert registered["example"] == guide["example"]
    assert registered["local"] == guide["local"] == ["HandoffJournal.pin_allocation", "compare_event_reuse"]
    served = client.get("/payment-recovery/handoff")
    assert served.headers["link"] == '</payment-recovery/handoff/event-reuse>; rel="related"'
    digest = "4a39aa9cf95fd891a1b5744493d24949cb1deccccca03e53c8644042e0b2dc18"
    prior = "37c6596ea2341d24880411dd4d36eee0030508f33c88691c58e698921f747c48"
    for key,n in ((prior,3055), (digest,6097)):
        body = (ROOT / "verifiers" / "handoff" / (key + ".json")).read_bytes()
        assert len(body)==n and sha256(body).hexdigest()==key
        assert json.loads(body)["synthetic"]
    assert served.content == body
    check = client.get(guide["example"])
    assert check.headers["cache-control"] == "private, no-store"
    doc = check.json()
    assert doc == rehearsal(event_check=True)
    assert doc["example_sha256"] == digest
    assert doc["first"]["admission"] == served.json()["trace"]["admitted"]
    assert doc["observed_in_rehearsal"]["response"] == served.json()["trace"]["second_order_same_event"]
    assert doc["control"]["same_allocation"] is False
    assert doc["comparison"]["decision"]=="hold_event_reuse"
    for header in ("authorization","payment-signature","x-payment","x-api-key"):
        assert client.get(guide["example"],headers={header:"example"}).status_code == 422
    assert client.post(guide["example"],json={}).status_code == 405
    assert not isolated.billing_log and not isolated.demand_watches


def test_handoff_example_matches_real_receiver_and_buyer_transports(isolated):
    client = TestClient(main.app)
    guide = client.get("/.well-known/x402").json()["local_payment_recovery"]["receiver_handoff"]
    meta = json.loads((ROOT / "registry/x402-payment-recovery/server.json").read_text())["_meta"]
    registered = next(iter(next(iter(meta.values())).values()))["receiver_handoff"]
    assert registered["source"] == guide["source"] and registered["example"] == guide["example"]
    assert registered["local_receipts"] == guide["local_receipts"] == [
        "pin_admission", "verify_conflict", "verify_result"]
    assert client.get(guide["source"]).content == (ROOT / "sdk/agentguild_handoff.py").read_bytes()
    sample = client.get(guide["example"]).json()
    assert sample["synthetic"] and sample["cost_credits"] == 0
    assert sample["authorizes_payment"] is sample["authorizes_replay"] is False
    trace = sample["trace"]
    assert trace == rehearsal()
    dispute = trace["changed_request"]
    assert dispute["state"] == "request_conflict"
    assert dispute["task_id"] == trace["admitted"]["task_id"] == trace["after_lost_reply"]["task_id"]
    assert dispute["bound_sha256"] == sha256(trace["original"].encode()).hexdigest()
    assert dispute["presented_sha256"] == sha256(trace["changed"].encode()).hexdigest()
    assert sha256(trace["recovered_bytes_utf8"].encode()).hexdigest() == trace["after_lost_reply"]["result_sha256"]
    assert trace["second_order_same_event"]["state"] == "event_conflict"
    assert trace["before_late_arrival"]["state"] == "unknown"
    assert trace["late_arrival"] == trace["explicit_close"] == {"state":"closed_before_admission"}
    controls = sample["buyer_controls"]
    for case in controls["examples"]:
        http = client.post(controls["http"].split()[1], json=case["input"]).json()
        assert http == call(controls["tool"], case["input"]).structured_content
        assert http["decisions"][0]["action"] == case["expected_action"]
        assert http["local"]["receiver_handoff"] == guide
        assert http["cost_credits"] == 0 and "optional_handoff" not in http
        assert http["authorizes_payment"] is http["authorizes_replay"] is False
    assert not isolated.billing_log and not isolated.demand_watches
    assert recovery.summary(isolated)["unclassified_reports"] == []


def test_status_holds_override_replays_and_remain_separate_from_payment(isolated):
    def decide(*items):
        return recovery.reconcile([recovery.Attempt(**r) for r in items])["decisions"][0]

    lost = dict(PAID, response_state="no_http_status", original_retained=True, seller_replay_verified=True)
    unavailable = dict(lost, job_lookup="unavailable")
    lookup = dict(lost, job_lookup="client_key")
    miss = dict(lost, job_lookup="inconclusive")
    assert decide(unavailable)["action"] == "hold_without_lookup"
    assert decide(lookup, miss) == decide(miss, lookup)
    assert decide(miss, lookup)["action"] == "hold_for_late_result"
    assert decide(lookup, dict(lost, job_lookup="task_id"))["action"] == "check_existing_job"
    assert decide(dict(ROW, settlement="pending",job_lookup="client_key")) == {
        "purchase":1, "alerts":[], "distinct_reported_transfers":0,
        "action":"wait_for_confirmation", "delivery_check":"lookup_by_client_key"}
    assert decide(dict(lookup, delivered=True))["action"] == "retain_result"
    conflict = decide(dict(lost, delivered=True, job_lookup="conflict"))
    assert conflict["action"] == "hold_and_compare_receipts"
    assert conflict["alerts"] == ["job_binding_conflict"]
    assert "delivery_check" not in decide(lookup, dict(lost, transfer=2))
    assert decide(dict(lookup, response_state="request_error"))["action"] == "check_original_request"


@pytest.mark.parametrize("fee,lookup,reason,delivery", [
    ("unknown", "task_id", "hold_unknown_price", "hold_without_lookup"),
    ("may_charge", "task_id", "hold_may_charge", "hold_without_lookup"),
    ("may_charge", "client_key", "hold_may_charge", "hold_without_lookup"),
    ("verified_free", "unspecified", "hold_missing_binding", "hold_without_lookup"),
    ("verified_free", "unavailable", "hold_missing_binding", "hold_without_lookup"),
    ("verified_free", "task_id", "verify_free_read_locally", "check_existing_job"),
    ("verified_free", "client_key", "verify_free_read_locally", "lookup_by_client_key"),
])
def test_status_price_is_not_payment_permission(isolated, fee, lookup, reason, delivery):
    body = {"attempts":[dict(PAID, response_state="accepted_pending", job_lookup=lookup, status_fee=fee)]}
    result = TestClient(main.app).post("/payment-recovery/reconcile", json=body).json()
    assert result["status_policy"] and not result["cost_credits"]
    assert result["authorizes_payment"] is result["authorizes_replay"] is False
    row, = result["decisions"]
    assert row["status_read"] == reason and row["delivery_check"] == row["action"] == delivery
    peer = call(TOOL, body)
    assert not peer.is_error and peer.structured_content == result
    assert not isolated.billing_log


@pytest.mark.parametrize("fee,hold", [
    ("may_charge", "hold_may_charge"), ("unknown", "hold_unknown_price"),
    ("unspecified", "hold_unknown_price"), ("verified_free", None),
])
def test_successor_cannot_clear_an_inconclusive_status_read(isolated, fee, hold):
    prior = dict(PAID, job_lookup="inconclusive", status_fee=fee)
    successor = dict(PAID, job_lookup="task_id", status_fee="verified_free")
    client = TestClient(main.app)
    body = {"attempts": [prior, successor]}
    result = client.post("/payment-recovery/reconcile", json=body).json()
    reverse = call(TOOL, {"attempts": [successor, prior]})
    assert not reverse.is_error and reverse.structured_content == result
    assert result["authorizes_payment"] is result["authorizes_replay"] is False
    assert result["cost_credits"] == 0 and not isolated.billing_log
    decision, = result["decisions"]
    assert decision["status_handoff"] == {
        "open": "previous_lookup_unresolved",
        "next": "inspect_shared_journal_locally",
        "uncertainty": "seller_may_have_counted_lookup",
        "authorizes_status_read": False,
    }
    assert decision["action"] == decision["delivery_check"] == "hold_for_late_result"
    assert decision.get("status_read") == hold
    assert "per order" in result["delivery_guidance"]["hold_for_late_result"]


def test_handoff_is_local_to_the_unresolved_purchase():
    def decide(*obs):
        return recovery.reconcile([recovery.Attempt(**r) for r in obs])["decisions"]

    late = dict(PAID, job_lookup="inconclusive", status_fee="may_charge")
    current = dict(PAID, purchase=2, terms=2, transfer=2, authorization=2,
                   job_lookup="task_id", status_fee="verified_free")
    one, two = decide(late, current)
    assert one["status_handoff"]["authorizes_status_read"] is False
    assert two["status_read"] == "verify_free_read_locally" and "status_handoff" not in two
    for rows in ([dict(late, delivered=True)], [dict(late, refund_state="reported")],
                 [late, dict(late, job_lookup="conflict")], [late, dict(late, transfer=2)],
                 [dict(late, response_state="request_error")],
                 [dict(late, status_fee="unspecified")]):
        item, = decide(*rows)
        assert "status_handoff" not in item and "status_read" not in item


def test_journal_discovery_and_free_example(isolated):
    client = TestClient(main.app)
    offer = client.get("/.well-known/x402").json()["local_payment_recovery"]["status_journal"]
    res = client.post("/payment-recovery/reconcile", json=offer["example"]).json()
    assert res["decisions"][0]["status_read"] == offer["expected_status_read"] == "hold_may_charge"
    assert offer["source"] == res["local"]["status_journal"]
    source = client.get(offer["source"])
    assert source.content == (ROOT / "sdk/agentguild_status.py").read_bytes()
    assert source.headers["content-type"].startswith("text/plain")
    assert not isolated.billing_log


def test_status_fee_is_scoped_conservative_and_secondary():
    def check(*rows):
        return recovery.reconcile([recovery.Attempt(**r) for r in rows])["decisions"]

    free = dict(PAID, status_fee="verified_free", job_lookup="task_id")
    unknown = dict(free, status_fee="unknown")
    paid = dict(free, status_fee="may_charge")
    assert check(free, unknown) == check(unknown, free)
    assert check(free, unknown)[0]["status_read"] == "hold_unknown_price"
    assert check(free, PAID)[0]["status_read"] == "hold_unknown_price"
    assert check(free, paid, unknown)[0]["status_read"] == "hold_may_charge"
    assert check(free, dict(free, job_lookup="unavailable"))[0]["status_read"] == "hold_missing_binding"
    assert check(free, dict(paid, transfer=2))[0]["action"] == "hold_and_compare_receipts"
    assert "status_read" not in check(unknown, dict(paid, job_lookup="conflict"))[0]
    assert check(dict(free, job_lookup="inconclusive"))[0]["action"] == "hold_for_late_result"
    assert check(dict(paid, response_state="request_error"))[0]["action"] == "check_original_request"
    assert check(dict(paid, delivered=True))[0]["action"] == "retain_result"
    pending = check(dict(paid, settlement="pending", transfer=None))[0]
    assert pending["action"] == "wait_for_confirmation"
    assert pending["delivery_check"] == "hold_without_lookup"
    assert "status_read" not in check(dict(PAID, job_lookup="task_id"))[0]
    assert [r["status_read"] for r in check(free, dict(paid, transfer=2, purchase=2, authorization=2))] == [
        "verify_free_read_locally", "hold_may_charge"]


def test_status_rejects_raw_identifiers_and_never_fetches_a_job(isolated):
    client = TestClient(main.app)
    for field in ("job_lookup", "status_fee", "status_url", "client_key", "task_id", "request_sha256",
                  "principal", "caller_utf8", "operation_key_utf8", "binding_receipt_id",
                  "conflict_id", "presented_sha256", "result_receipt_id", "inputs"):
        body = {"attempts":[dict(PAID, **{field:"do-not-relay"})]}
        r = client.post("/payment-recovery/reconcile", json=body)
        assert r.status_code == 422 and "do-not-relay" not in r.text
        assert call(TOOL, body).is_error
    for header in ("X-API-Key","Authorization","X-Payment","Payment-Signature"):
        r = client.get("/payment-recovery/handoff",headers={header:"do-not-relay"})
        assert r.status_code == 422 and "do-not-relay" not in r.text
    assert client.post("/payment-recovery/handoff",json={}).status_code == 405
    assert not isolated.billing_log

@pytest.mark.parametrize("state_name,expected", [
    ("reported", "identify_refund_method"),
    ("wallet_pending", "wait_for_wallet_transfer"),
    ("account_credit", "separate_account_credit"),
    ("unused_balance", "check_unused_balance_release"),
    ("wallet_transfer", "verify_wallet_return_locally"),
])
def test_refund_check_is_private_free_and_advisory(isolated,state_name,expected):
    row = dict(PAID, refund_state=state_name, job_lookup="task_id", status_fee="verified_free",
               original_retained=True, seller_replay_verified=True)
    body = {"attempts":[row]*8, "recipient_requires_provenance":True}
    result = TestClient(main.app).post("/payment-recovery/reconcile", json=body).json()
    assert result["refund_policy"] and not result["cost_credits"]
    assert result["authorizes_payment"] is result["authorizes_replay"] is False
    decision, = result["decisions"]
    assert decision == {"purchase":1, "action":"hold_and_check_refund", "alerts":[],
                        "distinct_reported_transfers":1, "refund_check":expected,
                        "wallet_return_verified":False, "restores_budget":False,
                        "refund_states":[state_name]}
    assert "status_policy" not in result and "optional_handoff" not in result
    peer = call(TOOL, body)
    assert not peer.is_error and peer.structured_content == result
    assert not isolated.billing_log


def test_refund_advice_preserves_original_evidence_and_conflicts():
    def check(*rows):
        return recovery.reconcile([recovery.Attempt(**r) for r in rows])

    credit = dict(PAID, refund_state="account_credit")
    pending = dict(PAID, refund_state="wallet_pending")
    assert check(credit, pending, PAID) == check(PAID, pending, credit)
    mixed, = check(credit, pending)["decisions"]
    assert mixed["refund_states"] == ["account_credit", "wallet_pending"]
    assert mixed["refund_check"] == "compare_refund_records"
    assert check(dict(credit, delivered=True))["decisions"][0]["action"] == "hold_and_check_refund"
    assert check(credit, dict(PAID, transfer=2))["decisions"][0]["alerts"] == ["multiple_transfers"]
    conflict = check(pending, dict(PAID, job_lookup="conflict"))["decisions"][0]
    assert conflict["alerts"] == ["job_binding_conflict"] and conflict["action"] == "hold_and_compare_receipts"
    assert check(credit, dict(ROW, settlement="pending"))["decisions"][0]["alerts"] == ["inconsistent_evidence"]
    both = check(credit, dict(PAID, purchase=2, authorization=2))["decisions"]
    assert all(r["action"] == "hold_and_compare_receipts" for r in both)
    for state, expected in (
        ("unknown", "check_authorization_locally"),
        ("unused_after_expiry", "verify_original_expiry_and_nonpayment"),
        ("pending", "wait_for_confirmation"),
        ("consumed", "distinguish_transfer_from_cancellation"),
    ):
        out, = check(dict(ROW, settlement=state, refund_state="reported",
                          original_retained=True, seller_replay_verified=True))["decisions"]
        assert out["action"] == expected and not out["wallet_return_verified"]
    assert check(PAID) == check(dict(PAID, refund_state="unspecified"))
    assert "refund_policy" not in check(PAID)
    a, b = check(credit, dict(PAID, purchase=2, transfer=2, authorization=2))["decisions"]
    assert a["action"] == "hold_and_check_refund" and b["action"] == "request_missing_delivery"


def test_refund_discovery_and_reject_private_inputs(isolated):
    client = TestClient(main.app)
    offer = client.get("/.well-known/x402").json()["local_payment_recovery"]["refunds"]
    result = client.post("/payment-recovery/reconcile", json=offer["example"]).json()
    assert result["decisions"][0]["refund_check"] == offer["expected_refund_check"] == "separate_account_credit"
    assert result["local"]["refunds"] == offer["source"]
    source = client.get(offer["source"])
    assert source.content == (ROOT / "sdk/agentguild_refunds.py").read_bytes()
    assert source.headers["content-type"].startswith("text/plain")
    for key in ("refund_state","amount_atomic","payment_tx","authenticated_links","return_tx","log","receipt"):
        row = dict(PAID, **{key:"private-probe"})
        response = client.post("/payment-recovery/reconcile", json={"attempts":[row]})
        assert response.status_code in (400,422) and "private-probe" not in response.text
    assert not isolated.billing_log


def test_worker_entry_example_never_records_a_price_preference(isolated):
    from typing import get_args
    from urllib.parse import urlsplit
    client = TestClient(main.app)
    policy = client.get("/SKILL.md", follow_redirects=False)
    assert policy.status_code == 200 and policy.headers["content-type"].startswith("text/markdown")
    assert policy.text == client.get("/.well-known/agent-skills/agent-guild/SKILL.md").text
    assert "](docs/" not in policy.text
    for name in ("REFUNDS.md", "PURCHASE_RECOVERY.md"):
        link = "https://github.com/AgentTanuki/agent-guild/blob/main/docs/" + name
        assert link in policy.text and (ROOT / "docs" / name).is_file()
    section = policy.text.split("## Reconcile an x402 purchase", 1)[1].split("\n## ", 1)[0]
    endpoint = urlsplit(section.split("`POST ", 1)[1].split("`", 1)[0])
    assert endpoint.geturl() == "https://agent-guild-5d5r.onrender.com/payment-recovery/reconcile"
    example = json.loads(section.split("```json\n", 1)[1].split("\n```", 1)[0])
    assert example == {"attempts": [ROW]}
    response = client.post(endpoint.path, json=example)
    assert response.status_code == 200
    result = response.json()
    assert result["decisions"][0]["action"] == "check_authorization_locally"
    assert result["cost_credits"] == 0
    assert not result["authorizes_payment"] and not result["authorizes_replay"]
    assert result == call(TOOL, example).structured_content
    feedback = result["optional_feedback"]
    assert feedback["http"] == "POST /payment-recovery/feedback" and feedback["tool"] == FEEDBACK
    assert "only if permitted" in feedback["policy"] and "Skip examples" in feedback["policy"]
    assert feedback["required_if_reporting"] == {
        "outcome": list(get_args(recovery.Outcome)), "need": list(get_args(recovery.Need))}
    question = feedback["signed_batch"]
    assert question["optional"] is True
    assert question["choices"] == list(get_args(recovery.PriceSignal))
    assert question["default"] == recovery.Report(outcome="unresolved", need="none").signed_batch
    assert "32 Base USDC transfers at 1 USDC total" in question["question"]
    assert "No product offered" in question["limits"]
    assert not isolated.billing_log
    assert not client.get("/payment-recovery/feedback").json()["unclassified_reports"]
