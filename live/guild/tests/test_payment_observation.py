"""A discovery response cannot establish terms for an unobserved operation."""
import asyncio
import base64
import json
import socket

import pytest

from app import preflight as p, reachability as r


ROOT = "https://unit.example"
TARGET = ROOT + "/a2a"
CARD = b'{"protocolVersion":"0.3","skills":[],"x402":{"price":"0.01"}}'
DUMMY = "0x" + "11" * 20


def requirement():
    return {"network": "eip155:8453", "scheme": "exact", "asset": "0x" + "22" * 20,
            "payTo": DUMMY, "amount": "10000", "maxTimeoutSeconds": 60}


def offer(resource=ROOT + "/"):
    return {"x402Version": 2, "accepts": [requirement()], "resource": {"url": resource}}


def field(value):
    return base64.b64encode(json.dumps(value).encode())


def response(headers=(), payload=b"", *, status=402):
    raw = f"HTTP/1.1 {status} Status\r\nContent-Type: application/json\r\n".encode()
    for item in headers:
        raw += b"pAyMenT-rEQuIrEd: " + item + b"\r\n"
    return raw + f"Content-Length: {len(payload)}\r\n\r\n".encode() + payload


def observe(headers=(), payload=b""):
    code, body = r._http_body_prefix(response(headers, payload), "GET")
    assert code == 402 and body.complete and body == payload
    return p._payment_root_observation(TARGET, body)


@pytest.mark.parametrize("body", [
    b"", b'{"error":{"code":"402","message":"Payment required"}}', b"<p>Unavailable</p>",
    b'{"x402Version":1,"accepts":[]}', json.dumps(offer()).encode(),
])
def test_status_and_body_alone_are_inconclusive(body):
    assert observe([], body) == "http_402_only"


@pytest.mark.parametrize("headers", [
    [b""], [b"not a header"], [field(offer()), field(offer())], [field([])],
    [field({})], [field(dict(offer(), x402Version=1))], [field(dict(offer(), x402Version="2"))],
    [field(dict(offer(), accepts=[]))], [field(dict(offer(), resource=None))],
    [field(offer("relative"))], [field(offer(""))],
    [base64.b64encode(b"\xff")], [field(dict(offer(), ignored=float("nan")))],
    [base64.b64encode(b'{"x402Version":1,' + json.dumps(offer()).encode()[1:])],
    [base64.b64encode(b"[" * 1400 + b"]" * 1400)],
])
def test_no_inference_from_unusable_terms(headers):
    assert observe(headers) == "inconclusive_header"


@pytest.mark.parametrize("key,bad", [
    ("network", ""), ("network", "base"), ("scheme", " "), ("asset", ""),
    ("payTo", ""), ("amount", 1000), ("amount", "0"), ("amount", "1.0"),
    ("amount", "1e3"), ("maxTimeoutSeconds", True), ("maxTimeoutSeconds", 0),
])
def test_each_row_has_to_pass(key, bad):
    v = offer()
    v["accepts"].append({**requirement(), key: bad})
    assert observe([field(v)]) == "inconclusive_header"


@pytest.mark.parametrize("url", [
    TARGET, ROOT + "/?other=1", ROOT + "/#another", ROOT + ".invalid/", "http://unit.example/",
])
def test_different_resource_cannot_bind_the_probe(url):
    assert observe([field(offer(url))]) == "x402_v2_other_resource"


def test_complete_header_does_not_depend_on_complete_body():
    head = field(offer())
    raw = response([head], b"x" * r.PROBE_MAX_BYTES)
    _, part = r._http_body_prefix(raw[:r.PROBE_MAX_BYTES], "GET")
    assert not part.complete
    assert p._payment_root_observation(TARGET, part) == "x402_v2_root_terms"
    end = raw.index(b"\r\n\r\n") + 4
    for stop in range(end):
        _, short = r._http_body_prefix(raw[:stop], "GET")
        assert p._payment_root_observation(TARGET, short) == "http_402_only"


def test_non_402_or_non_get_response_has_no_payment_metadata():
    for status, method in ((200, "GET"), (403, "GET"), (402, "HEAD"), (402, "POST")):
        _, prefix = r._http_body_prefix(response([field(offer())], status=status), method)
        assert not prefix.payment_required


def test_preserve_empty_body_header_and_do_not_change_wire_request(monkeypatch):
    header = field(offer())

    class Stub:
        def __init__(self):
            self.data = response([header])
            self.requests = []
            self.closed = False

        def settimeout(self, timeout):
            assert timeout > 0

        def sendall(self, raw):
            self.requests.append(raw)

        def recv(self, n):
            part = min(n, 19)
            result, self.data = self.data[:part], self.data[part:]
            return result

        def close(self):
            self.closed = True

    sock = Stub()
    monkeypatch.setattr(r, "_resolve_and_screen", lambda *args:
                        (True, [(socket.AF_INET, "93.184.216.34")], "ok"))
    monkeypatch.setattr(r, "_connect_pinned", lambda *args: sock)
    code, body, error = p._probe_get(TARGET, "/")
    assert code == 402 and body == b"" and not error and sock.closed
    assert body.payment_required == (header,)
    assert p._payment_root_observation(TARGET, body) == "x402_v2_root_terms"
    assert len(sock.requests) == 1
    sent, = sock.requests
    assert sent.startswith(b"GET / HTTP/1.1\r\nHost: unit.example\r\n")
    assert b"payment" not in sent.lower() and b"authorization" not in sent.lower()


def use_stub(monkeypatch, headers):
    seen = []
    monkeypatch.setattr(r, "liveness_probe", lambda *args, **kwargs: dict(
        status="recently_reachable", evidence_level="protocol_handshake"))

    def get(url, path, timeout_ctx=None):
        seen.append(path)
        assert url == TARGET
        if path == "/.well-known/agent-card.json":
            return 200, CARD, ""
        assert path == "/"
        return (*r._http_body_prefix(response(headers), "GET"), "")

    monkeypatch.setattr(p, "_probe_get", get)
    return seen


def assert_unscored(out, hint):
    which = "payment_claim_holds"
    row, = [t for t in out["checks"] if t["check"] == which]
    assert row["status"] == "unknown" and row["root_observation"] == hint
    assert which in out["unknowns"] and which not in out["scored"] and which not in out["failed"]
    assert DUMMY not in json.dumps(out) and field(offer()).decode() not in json.dumps(out)


@pytest.mark.parametrize("headers,hint", [
    ([], "http_402_only"), ([b"no"], "inconclusive_header"),
    ([field(offer())], "x402_v2_root_terms"),
    ([field(offer(TARGET))], "x402_v2_other_resource"),
])
def test_card_operation_is_unobserved(monkeypatch, headers, hint):
    seen = use_stub(monkeypatch, headers)
    assert_unscored(p.run(TARGET), hint)
    assert seen == ["/.well-known/agent-card.json", "/"]


def test_http_and_mcp_preserve_limits(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from fastmcp import Client
    from app import abuse, main, mcp_server
    from app.store import Store

    abuse.reset()
    store = Store(path=str(tmp_path / "empty.json"))
    for module in (main, mcp_server):
        monkeypatch.setattr(module, "store", store)
    seen = use_stub(monkeypatch, [field(offer())])
    http = TestClient(main.app).get("/preflight", params={"url": TARGET},
                                    headers={"User-Agent": "python-httpxish/1.0"})
    assert http.status_code == 200
    assert_unscored(http.json(), "x402_v2_root_terms")

    async def probe():
        async with Client(mcp_server.mcp) as client:
            result = await client.call_tool("guild_preflight", {"url": TARGET})
            data = result.data
            return json.loads(data[0].text) if isinstance(data, list) else data

    assert_unscored(asyncio.run(probe()), "x402_v2_root_terms")
    assert seen == ["/.well-known/agent-card.json", "/"] * 2
