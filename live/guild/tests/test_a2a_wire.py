"""Bounded HTTP exchanges over a preselected socket, entirely local."""
from io import BytesIO
import json
import socket

import pytest
from app import a2a_wire as wire
from app.a2a_client import MAX_REPLY_BYTES


URL = "https://worker.example.org/a2a?b=1&a&a=3"


class Fixture:
    def __init__(self, raw):
        self.sent = bytearray()
        self.raw = raw
        self.closed = False

    def sendall(self, data):
        self.sent.extend(data)

    def settimeout(self, timeout):
        assert 0 < timeout <= 30

    def makefile(self, _):
        return BytesIO(self.raw)

    def close(self):
        self.closed = True


def fake(monkeypatch, raw):
    resolved, calls = [], []
    sock = Fixture(b"HTTP/1.1 200 OK\r\nConnection: close\r\n" + raw)

    def resolve(host, port):
        resolved.append((host, port))
        return True, [(socket.AF_INET, "192.0.2.5")], "ok"

    def connect(scheme, host, family, address, port):
        assert scheme == "https" and family == socket.AF_INET and port == 443
        assert host == "worker.example.org" and address == "192.0.2.5"
        calls.append(address)
        return sock

    monkeypatch.setattr(wire, "_resolve_and_screen", resolve)
    monkeypatch.setattr(wire, "_connect_pinned", connect)
    return sock, resolved, calls


@pytest.mark.parametrize("rpc", [None, {"id": "i1", "method": "message/send"}])
@pytest.mark.parametrize("body", [
    b"Content-Length: 2\r\n\r\n{}",
    b"Transfer-Encoding: chunked\r\n\r\n2\r\n{}\r\n0\r\n\r\n",
    b"\r\n{}",
])
def test_wire(monkeypatch, rpc, body):
    sock, resolved, calls = fake(monkeypatch, body)
    assert wire.exchange(URL, rpc) == (200, b"{}")
    assert resolved == [("worker.example.org", 443)] and len(calls) == 1 and sock.closed
    headers, content = bytes(sock.sent).split(b"\r\n\r\n")
    method = b"GET" if rpc is None else b"POST"
    assert headers.startswith(method + b" /a2a?b=1&a&a=3 HTTP/1.1\r\n")
    assert b"Host: worker.example.org" in headers
    assert b"Authorization" not in headers and b"Cookie" not in headers
    assert (json.loads(content) == rpc) if rpc else (content == b"")


@pytest.mark.parametrize("body", [
    b"Content-Length: 3\r\n\r\n{}",
    b"Content-Length: 65537\r\n\r\n{}",
    b"Transfer-Encoding: chunked\r\n\r\n2\r\n{}\r\n",
    b"Content-Encoding: deflate\r\n\r\n{}",
    b"\r\n" + b"x" * (MAX_REPLY_BYTES + 1),
])
def test_wire_incomplete(monkeypatch, body):
    sock, resolved, calls = fake(monkeypatch, body)
    with pytest.raises(wire.WireError):
        wire.exchange(URL, {"id": 5})
    assert sock.closed and len(resolved) == len(calls) == 1


def test_get_card_only_after_auth(monkeypatch):
    from app import main
    monkeypatch.setattr(main, "a2a_exchange", lambda *a: pytest.fail("unexpected request"))
    with pytest.raises(main.HTTPException) as exc:
        main.discover_external_provider({"well_known": URL}, x_api_key=None)
    assert exc.value.status_code == 401


@pytest.mark.parametrize("headers", [b"", b"Content-Length: 2\r\n"])
def test_close_framing_on_local_connection(monkeypatch, headers):
    client, peer = socket.socketpair()
    with client, peer:
        peer.sendall(b"HTTP/1.1 200 OK\r\nConnection: close\r\n" + headers + b"\r\n{}")
        peer.shutdown(socket.SHUT_WR)
        monkeypatch.setattr(wire, "_resolve_and_screen",
                            lambda *a: (True, [(socket.AF_INET, "192.0.2.5")], "ok"))
        monkeypatch.setattr(wire, "_connect_pinned", lambda *a: client)
        assert wire.exchange(URL) == (200, b"{}")
        assert peer.recv(4096).startswith(b"GET /a2a?b=1&a&a=3 ")
