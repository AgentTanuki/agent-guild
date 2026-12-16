"""Single-request A2A transport for JSON-RPC calls and public cards."""
from __future__ import annotations

from http.client import HTTPConnection, HTTPException
import json
import time
from urllib.parse import urlsplit

from .a2a_client import MAX_REPLY_BYTES, _target
from .reachability import _connect_pinned, _resolve_and_screen


class WireError(ValueError):
    pass


def exchange(url: str, rpc: dict | None = None) -> tuple[int, bytes]:
    """GET a card or POST exactly once. Never forward credentials or follow links.

    Reuse the probe's address checks and verified socket. Probe fragments can
    establish contact but cannot be reused for deliveries. Read the whole
    HTTP representation here, bounded before JSON parsing.
    """
    parts = urlsplit(_target(url))
    host = parts.hostname
    port = parts.port or (443 if parts.scheme == "https" else 80)
    path = parts.path or "/"
    if "?" in url:
        path += "?" + parts.query
    data = json.dumps(rpc, allow_nan=False).encode() if rpc is not None else None
    limit = MAX_REPLY_BYTES if data is not None else 512 * 1024
    agent = "invoker" if data is not None else "discovery"
    headers = {"User-Agent": "agent-guild-" + agent + "/1", "Host": parts.netloc,
               "Accept": "application/json", "Accept-Encoding": "identity",
               "Connection": "close"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    deadline = time.monotonic() + 30
    ok, addresses, _ = _resolve_and_screen(host, port)
    if not ok or not addresses:
        raise WireError("no permitted address")
    family, address = addresses[0]
    conn = HTTPConnection(host, port)
    conn.auto_open = 0
    sock = _connect_pinned(parts.scheme, host, family, address, port)
    conn.sock = sock

    def remaining():
        seconds = deadline - time.monotonic()
        if seconds <= 0:
            raise TimeoutError("A2A timeout")
        sock.settimeout(seconds)

    try:
        remaining()
        conn.request("GET" if data is None else "POST", path, body=data, headers=headers)
        remaining()
        with conn.getresponse() as response:
            encoding = response.getheader("Content-Encoding", "identity").strip().lower()
            coding = response.getheader("Transfer-Encoding")
            length = response.getheader("Content-Length")
            if encoding != "identity" or (coding is not None and
                    (coding.lower() != "chunked" or length is not None)):
                raise WireError("unsupported message encoding")
            if length is not None and (not length.isascii() or not length.isdigit()
                                       or len(length) > 10 or int(length) > limit):
                raise WireError("invalid or oversized response length")
            body = bytearray()
            while not response.isclosed() and len(body) <= limit:
                remaining()
                chunk = response.read1(min(limit + 1 - len(body), 8192))
                if not chunk:
                    break
                body.extend(chunk)
            if len(body) > limit or (length is not None and len(body) != int(length)):
                raise WireError("oversized or incomplete response")
            return response.status, bytes(body)
    except HTTPException as exc:
        raise WireError("incomplete HTTP response") from exc
    finally:
        conn.close()
