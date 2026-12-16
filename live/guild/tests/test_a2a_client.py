"""Offline A2A 0.3 tests. No network."""
import base64
import hashlib
import json
import os
os.environ["GUILD_DATA"] = ""

import httpx
import pytest

from app import main
from app.a2a_client import MAX_REPLY_BYTES, STATES, observe, select_endpoint
from app.store import Store


HOME = "https://worker.example.org"
RPC = HOME + "/a2a?b=2&a=1&a=3"
CARD = HOME + "/.well-known/agent-card.json"
V03 = {"protocolBinding": "JSONRPC", "protocolVersion": "0.3", "url": RPC}


@pytest.mark.parametrize("card", [
    {"url": RPC}, {"url": RPC, "protocolVersion": "0.3.0"},
    {"url": HOME, "preferredTransport": "HTTP+JSON", "additionalInterfaces": [
        {"transport": "JSONRPC", "url": RPC}]},
    {"url": HOME, "supportedInterfaces": [
        dict(V03, protocolVersion="1.0", url=HOME), V03]},
    {"supportedInterfaces": [dict(V03, protocolBinding="GRPC", url=HOME),
                             dict(V03, tenant="a"), V03, dict(V03, url=HOME)]},
])
def test_preserve_first_compatible_advertised_url(card):
    assert select_endpoint(card) == RPC


@pytest.mark.parametrize("card", [
    {}, None, [], {"url": HOME, "protocolVersion": "1.0"},
    {"url": HOME, "protocolVersion": 0.3}, {"url": HOME, "preferredTransport": "GRPC"},
    {"url": HOME, "supportedInterfaces": []},
    {"url": HOME, "supportedInterfaces": [None, V03]},
    {"url": HOME, "supportedInterfaces": [dict(V03, protocolVersion="1.0")]},
    {"url": HOME, "supportedInterfaces": [dict(V03, tenant="tenant")]},
    {"url": HOME, "supportedInterfaces": [dict(V03, url="")]},
    {"supportedInterfaces": [dict(V03, url=RPC+"#fragment")]},
    {"supportedInterfaces": [dict(V03, url=RPC+" ")]},
    {"supportedInterfaces": [dict(V03, url="file:///tmp/unsupported")]},
])
def test_no_silent_homepage_fallback(card):
    with pytest.raises(ValueError):
        select_endpoint(card)


@pytest.mark.parametrize("code,doc,expected", [
    (200, {"url": HOME, "skills": [{"id": "calc"}], "supportedInterfaces": [V03]}, 200),
    (404, {"url": HOME}, 502), (302, {"url": HOME}, 502), (200, [], 422),
    (200, {"url": RPC, "skills": [3]}, 422),
    (200, {"url": RPC, "skills": [{"id": 2}]}, 422),
])
def test_discovery(monkeypatch, code, doc, expected):
    called = []

    def get(url):
        assert url == CARD
        return code, json.dumps(doc).encode()

    def register(**kw):
        called.append(kw)
        return dict(kw, id="external", reachability={"status": "declared_unverified"})

    monkeypatch.setattr(main, "a2a_exchange", get)
    def check_key(key):
        assert key == "buyer"

    monkeypatch.setattr(main, "_rate_limit_key_op", check_key)
    monkeypatch.setattr(main.store, "agent_for_presented_key", lambda k: {"id": "buyer"})
    monkeypatch.setattr(main.store, "register_external_provider", register)
    if expected == 200:
        info = main.discover_external_provider({"well_known": CARD}, x_api_key="test")
        assert info["endpoint"] == called[0]["endpoint"] == RPC
        assert called[0]["capabilities"] == ["calc"]
        assert called[0]["agent_card"]["url"] == HOME and len(called) == 1
    else:
        with pytest.raises(main.HTTPException) as ex:
            main.discover_external_provider({"well_known": CARD}, x_api_key="test")
        assert ex.value.status_code == expected and not called


TEXT = {"kind": "text", "text": "2"}
DATA = {"kind": "data", "data": {"value": 2}}
ART = {"artifactId": "answer", "parts": [TEXT, DATA]}
TASK = {"kind": "task", "contextId": "ctx1", "id": "rem1",
        "status": {"state": "completed"}, "artifacts": [ART]}
MSG = {"kind": "message", "messageId": "m1", "role": "agent", "parts": [TEXT]}


def response(result=TASK, rpc_id="i1", **extra):
    return json.dumps({"id": rpc_id, "jsonrpc": "2.0", "result": result, **extra},
                      ensure_ascii=False).encode()


@pytest.mark.parametrize("raw", [
    b"", b"ok", b"[]", b"null", b"\xff", b'{"x":NaN}', b'{"x":1e999}',
    b'{"x":"\\udfff"}', b'{"id":0,' + response()[1:], response(error=None),
    response(jsonrpc="1.0"), response(rpc_id="other"), response({}),
    response(dict(TASK, status={"state": []})), response(dict(TASK, contextId="")),
    response(dict(TASK, status={"state": "ok"})), response(dict(TASK, id=None)),
    response(dict(MSG, role="user")), response(dict(MSG, parts=[])),
    b" " * MAX_REPLY_BYTES + response(),
])
def test_malformed_or_mismatched(raw):
    assert not observe(200, raw, "i1").protocol_ok


@pytest.mark.parametrize("code", [206, 301, 402, 500])
def test_non_success(code):
    assert not observe(code, response(), "i1").protocol_ok


@pytest.mark.parametrize("result", [
    MSG, dict(TASK, artifacts=[]), dict(TASK, artifacts=[ART, ART]),
    dict(TASK, artifacts=[dict(ART, parts=[{"kind": "text", "text": " "}])]),
    dict(TASK, artifacts=[dict(ART, parts=[{"kind": "data", "data": {}}])]),
    dict(TASK, artifacts=[dict(ART, parts=[{"kind": "file", "file": {"uri": RPC}}])]),
    dict(TASK, artifacts=[dict(ART, artifactId="")]),
    *[dict(TASK, status={"state": state}) for state in sorted(STATES - {"completed"})],
])
def test_contact_only(result):
    obs = observe(200, response(result), "i1")
    assert obs.protocol_ok and not obs.has_delivery


@pytest.fixture()
def local(monkeypatch, tmp_path):
    monkeypatch.delenv("GUILD_STORE_PATH", raising=False)
    s = Store(path=str(tmp_path / "guild.json"))
    buyer = s.register_agent("Requester", ["hiring"], {})
    worker = s.register_agent("Worker", ["calc"], {})
    s.set_agent_endpoint(worker["id"], RPC, verify=False)
    task = s.create_task(buyer["id"], worker["id"], "calc")
    monkeypatch.setattr(main, "store", s)
    monkeypatch.setattr(main, "a2a_exchange", lambda *a, **kw: pytest.fail("unexpected send"))
    return s, buyer, worker, task


def install(monkeypatch, maker):
    sent = []

    def send(url, rpc):
        assert url == RPC
        msg = rpc["params"]["message"]
        assert rpc["method"] == "message/send" and msg["kind"] == "message"
        assert msg["messageId"] == rpc["id"]
        sent.append(rpc)
        reply = maker(rpc["id"])
        return reply.status_code, reply.content

    monkeypatch.setattr(main, "a2a_exchange", send)
    return sent


def call(local, **params):
    s, buyer, worker, task = local
    body = {"message": "1 + 1", "task_id": task["id"], **params}
    return main.invoke_agent(worker["id"], body, x_api_key=buyer["api_key"])


@pytest.mark.parametrize("case", ["working", "error", "message", "timeout", "oversize", "payment"])
def test_holds_task_no_retry(local, monkeypatch, case):
    s, _, _, task = local

    def reply(key):
        if case == "timeout":
            raise TimeoutError("fixture")
        if case == "working":
            raw = response(dict(TASK, status={"state": "working"}), key)
        elif case == "message":
            raw = response(MSG, key)
        elif case == "oversize":
            raw = response(TASK, key) + b" " * MAX_REPLY_BYTES
        elif case == "payment":
            return httpx.Response(402, content=response(TASK, key))
        else:
            raw = response(TASK, key, error={"code": -1})
        return httpx.Response(200, content=raw)

    sent = install(monkeypatch, reply)
    result = call(local)
    assert len(sent) == 1 and result["delivery"] is None and not result["task_bound"]
    assert result["invocation_verified"] == (case in ("working", "message"))
    saved = s.get_task(task["id"])
    assert saved["outcome"] == "open" and "guild_observed_invocation" not in saved["metadata"]
    inv = s.outbound_invocations[result["invocation_id"]]
    assert inv["status"] == "closed" and inv["receipt_ref"] is None
    with pytest.raises(main.HTTPException) as ex:
        call(local)
    assert ex.value.status_code == 409 and len(sent) == 1


def test_full_bytes_and_no_overwrite(local, monkeypatch):
    s, _, _, task = local
    part = {"kind": "text", "text": "四" * 4600}
    result = dict(TASK, artifacts=[dict(ART, parts=[part])])
    sent = install(monkeypatch, lambda key: httpx.Response(200, content=response(result, key)))
    r = call(local)
    assert len(sent) == 1 and r["response_truncated"] and len(r["response"]) == 4000
    assert r["remote_task_id"] == "rem1" and r["task_bound"] and r["invocation_verified"]
    raw = response(result, r["invocation_id"])
    saved = s.get_task(task["id"])
    assert r["delivery"]["bytes"] == len(raw)
    assert saved["deliverable_hash"] == "0x" + hashlib.sha256(raw).hexdigest()
    assert saved["deliverable_url"] is None
    assert base64.b64decode(r["delivery"]["response_base64"]) == raw
    assert saved["metadata"]["guild_observed_invocation"] == r["invocation_id"]
    assert saved["metadata"]["receipt_auth"] == "guild_observed"
    if s.backend:
        assert s.backend.fetch_task(task["id"])["metadata"] == saved["metadata"]
        assert s.backend.fetch_invocation(r["invocation_id"])["receipt_ref"] == task["id"]
    with pytest.raises(main.HTTPException) as err:
        call(local)
    assert err.value.status_code == 409 and len(sent) == 1
    ledger = s.append_task_to_ledger(task["id"])
    assert ledger["provenance"] == "guild_mediated"
    assert ledger["evidence"]["semantics"]["outcome"]["reputation_effect"] == "neutral"


def test_late_reply(local, monkeypatch):
    s, _, _, task = local

    def reply(key):
        s.submit_receipt(task["id"], "0x" + "1" * 64, receipt_auth="worker_key")
        return httpx.Response(200, content=response(TASK, key))

    sent = install(monkeypatch, reply)
    r = call(local)
    assert len(sent) == 1 and r["invocation_verified"] and not r["task_bound"]
    saved = s.get_task(task["id"])
    assert saved["metadata"]["receipt_auth"] == "worker_key"
    assert "guild_observed_invocation" not in saved["metadata"]


def test_changed_endpoint(local, monkeypatch):
    s, _, worker, task = local

    def reply(key):
        s.set_agent_endpoint(worker["id"], HOME, verify=False)
        return httpx.Response(200, content=response(TASK, key))

    install(monkeypatch, reply)
    r = call(local)
    assert not r["invocation_verified"] and not r["task_bound"]
    assert s.get_task(task["id"])["outcome"] == "open"


@pytest.mark.parametrize("values", [{"task_id": []}, {"task_id": "missing"}, {"message": " "}])
def test_invalid_binding_no_send(local, values):
    with pytest.raises(main.HTTPException) as ex:
        call(local, **values)
    assert ex.value.status_code in (409, 422)


def test_wrong_parties_no_send(local):
    s, buyer, worker, task = local
    other = s.register_agent("Other", [], {})
    with pytest.raises(main.HTTPException) as ex:
        call((s, other, worker, task))
    assert ex.value.status_code == 409
    with pytest.raises(main.HTTPException) as ex:
        call((s, buyer, other, task))
    assert ex.value.status_code == 409


def test_interface_bound_availability(local):
    from app import reachability
    s, _, worker, _ = local
    raw = json.dumps({"url": HOME, "supportedInterfaces": [V03],
                      "agentGuild": {"execution": {"version": "worker-execution-v1",
                                                   "accepting_work": False}}}).encode()
    assert reachability._execution_declaration(raw, HOME) is None
    claim = reachability._execution_declaration(raw, RPC)
    assert claim and claim["accepting_work"] is False
    s.get_agent(worker["id"])["reachability"] = {"execution_availability": claim}
    with pytest.raises(main.HTTPException) as exc:
        call(local)
    assert exc.value.status_code == 409 and "accepting work" in exc.value.detail


def test_eight_senders_one_attempt_and_restart(local, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    s, buyer, worker, task = local
    ready = Barrier(8, timeout=10)

    def contender(_):
        ready.wait()
        try:
            return call(local)["task_bound"]
        except main.HTTPException as exc:
            assert exc.status_code == 409
            return False

    monkeypatch.setattr(main, "_rate_limit_key_op", lambda key: None)
    sent = install(monkeypatch, lambda key: httpx.Response(200, content=response(TASK, key)))
    with ThreadPoolExecutor(max_workers=8) as pool:
        assert sum(pool.map(contender, range(8))) == 1
    assert len(sent) == 1
    reloaded = Store(path=s.path)
    assert not reloaded.invocation_task_open(task["id"], buyer["id"], worker["id"])
    assert reloaded.get_task(task["id"])["metadata"]["a2a_attempt_id"] == sent[0]["id"]


def test_crash_before_send_leaves_no_delivery_and_holds_retry(local):
    s, buyer, worker, task = local
    assert s.start_a2a_attempt(worker["id"], buyer["id"], task["id"], RPC)
    after = Store(path=s.path)
    assert not after.start_a2a_attempt(worker["id"], buyer["id"], task["id"], RPC)
    current = after.get_task(task["id"])
    assert current["outcome"] == "open"
    assert "guild_observed_invocation" not in current["metadata"]


def test_requester_cannot_forge_reservation(local):
    s, buyer, worker, _ = local
    task = s.create_task(buyer["id"], worker["id"], "calc",
                         metadata={"a2a_attempt_id": "untrusted"})
    assert s.invocation_task_open(task["id"], buyer["id"], worker["id"])
