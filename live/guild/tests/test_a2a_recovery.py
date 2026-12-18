"""The advertised recovery example must be safe to copy into message/send."""
import json

from fastapi.testclient import TestClient
import pytest

from app import a2a, a2a_recovery, a2a_x402, abuse, callerproof, main, payments, state, x402
from app.store import Store

HOST = "https://agent-guild-5d5r.onrender.com"
SAMPLE = a2a_recovery.EXAMPLE
ROW = json.loads(SAMPLE)["args"]["attempts"][0]
PAID = dict(ROW, settlement="confirmed", transfer=1)
PRIVATE = "never-store-this"


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    db = Store(path=str(tmp_path / "isolated.json"))
    for module in (main, a2a, state):
        monkeypatch.setattr(module, "store", db)
    monkeypatch.setenv("GUILD_X402_ENABLED", "1")
    monkeypatch.setenv("GUILD_X402_PAY_TO", "0x" + "11" * 20)
    monkeypatch.setenv("GUILD_BILLING_ENFORCED", "1")
    monkeypatch.setattr(abuse, "_hits", {})

    def forbidden(*args, **kwargs):
        pytest.fail("recovery reached settlement, identity, or ordinary message handling")

    for module, name in ((payments, "authorize"), (x402, "_facilitator"),
                         (a2a, "_verify_a2a_caller_proof"),
                         (a2a_x402, "handle_payment_submission")):
        monkeypatch.setattr(module, name, forbidden)
    yield TestClient(main.app, base_url=HOST), db
    assert not db.billing_log
    assert PRIVATE not in str(db.events)


def send(client, text=SAMPLE, headers=None, message=None, params=None, rpc_id="trial"):
    msg = {"role": "user", "kind": "message", "messageId": "example",
           "parts": [{"kind": "text", "text": text}], **(message or {})}
    return client.post("/a2a", headers=headers, json={
        "jsonrpc": "2.0", "id": rpc_id, "method": "message/send",
        "params": {"message": msg, **(params or {})}})


def result(response):
    assert response.status_code == 200 and response.headers["cache-control"] == "private, no-store"
    data = response.json()
    assert data["jsonrpc"] == "2.0" and data["id"] == "trial"
    reply = data["result"]
    assert reply["kind"] == "message" and reply["role"] == "agent"
    part, = reply["parts"]
    assert part["kind"] == "text"
    value = json.loads(part["text"])
    assert value["authorizes_payment"] is value["authorizes_replay"] is False
    assert value["cost_credits"] == 0
    return value


@pytest.mark.parametrize("path", ["/.well-known/agent-card.json", "/.well-known/agent.json"])
def test_production_size_with_billing_and_signature(fixture, path):
    client, db = fixture
    r = client.get(path)
    card = r.json()
    assert card["url"] == HOST + "/a2a" and len(card["signatures"]) == 1
    assert any(e["uri"] == a2a_x402.EXTENSION_URI for e in card["capabilities"]["extensions"])
    assert len(r.content) <= 5120
    skill, = [x for x in card["skills"] if x["id"] == "guild.recover"]
    assert "payment recovery" in skill["name"].lower()
    assert "duplicate payment" in skill["description"].lower()
    example, = skill["examples"]
    n = len(db.events)
    value = result(send(client, example))
    assert value["decisions"][0]["action"] == "check_authorization_locally"
    assert "optional_handoff" not in value and len(db.events) == n


@pytest.mark.parametrize("rows", [
    [ROW], [PAID], [PAID] * 32,
    [dict(PAID, delivered=True), dict(PAID, authorization=2, transfer=2)],
    [dict(PAID, job_lookup="client_key", status_fee="may_charge")],
    [dict(PAID, refund_state="account_credit")],
    [PAID, dict(PAID, purchase=2, authorization=2)],
])
@pytest.mark.parametrize("proof", [False, True])
def test_same_decision_as_rest(fixture, rows, proof):
    client, db = fixture
    args = {"attempts": rows, "recipient_requires_provenance": proof}
    r = client.post("/payment-recovery/reconcile", json=args)
    assert r.status_code == 200
    n = len(db.events)
    for invocation in ({"skill": "guild.recover", "args": args},
                       {"skill_id": "guild.recover", **args},
                       {"skillId": "guild.recover", "input": args}):
        assert result(send(client, json.dumps(invocation))) == r.json()
    assert len(db.events) == n
    if rows == [PAID]:
        assert ("optional_handoff" in r.json()) == proof


def rejected(r):
    assert r.status_code == 200 and r.headers["cache-control"] == "private, no-store"
    assert r.json()["error"]["code"] == -32602 and "result" not in r.json()
    assert PRIVATE not in r.text


@pytest.mark.parametrize("text", [
    SAMPLE[:-1], SAMPLE.replace('"purchase":1', '"purchase":2,"purchase":1'),
    SAMPLE.replace('"authorization":1', '"authorization":true'),
    SAMPLE.replace('"terms":1', '"terms":0'),
    SAMPLE.replace('"terms":1', '"terms":33'),
    SAMPLE.replace('"delivered":false', '"delivered":"false"'),
    SAMPLE.replace('"args":', '"args":{},"args":'),
    SAMPLE.replace('"args":', '"skill":"guild.check","args":'),
    SAMPLE.replace('"args":', '"skill_id":"guild.report","args":'),
    SAMPLE.replace('"args":', '"url":"' + PRIVATE + '","args":'),
    SAMPLE.replace('"args":', '"arguments":{},"args":'),
    SAMPLE.replace('"args":', '"metadata":{},"args":'),
    json.dumps({"skill": "guild.recover", "attempts": [dict(ROW, wallet=PRIVATE)]}),
    json.dumps({"skill": "guild.recover", "attempts": [ROW] * 33}),
    '{"skill":"guild.recover","args":{"attempts":[]}}',
    '{"skill":"guild.recover"}',
])
def test_private_invalid_requests(fixture, text):
    client, db = fixture
    n = len(db.events)
    rejected(send(client, text))
    assert len(db.events) == n


@pytest.mark.parametrize("header", ["X-Payment", "Payment-Signature", "Authorization",
                                    "X-API-Key", callerproof.HTTP_HEADER])
def test_no_credentials(fixture, header):
    rejected(send(fixture[0], headers={header: PRIVATE}))


def test_no_mixed_actions_even_with_task_and_payment(fixture):
    client, db = fixture
    n = len(db.events)
    task = {"taskId": "unrelated", "metadata": {a2a_x402.STATUS_KEY: "payment-submitted",
                                              a2a_x402.PAYLOAD_KEY: PRIVATE}}
    for text in (SAMPLE, SAMPLE.replace("recover", r"\u0072ecover"),
                 SAMPLE.replace('"args":', '"skill":"guild.check","args":')):
        rejected(send(client, text, message=task))
    rejected(send(client, message={"parts": [{"kind": "data", "data": json.loads(SAMPLE)}], **task}))
    rejected(send(client, message={"parts": [{"kind": "text", "text": p}
                                             for p in ('{"skill":', SAMPLE[9:])]}))
    rejected(send(client, message={"metadata": {callerproof.A2A_METADATA_KEY: PRIVATE}}))
    rejected(send(client, message={"role": "agent"}))
    rejected(send(client, params={"metadata": {"raw": PRIVATE}}))
    rejected(send(client, params={"configuration": {"pushNotificationConfig": {"url": PRIVATE}}}))
    rejected(send(client, rpc_id={"private": PRIVATE}))
    assert len(db.events) == n


def test_sdk_configuration_and_read_rate_limit(fixture, monkeypatch):
    client, _ = fixture
    monkeypatch.setenv("GUILD_ABUSE_CONTROLS", "1")
    monkeypatch.setenv("GUILD_RL_READ_BURST", "1")
    result(send(client, params={"configuration": {"acceptedOutputModes": ["text/plain"],
                                                "blocking": True}}))
    assert send(client).status_code == 429


def test_regular_messages_still_reach_their_own_handlers():
    assert not a2a_recovery._matches('{"skill":"guild.report","args":{"skill":"guild.recover"}}')
    assert not a2a_recovery._matches("Tell me about guild.recover")
    assert not a2a_recovery._matches('{"skill":"guild.check"}')
