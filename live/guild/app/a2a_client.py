"""Local interpretation of public cards for AG's A2A 0.3 JSON-RPC client.

Discovery never implies a job, control of an endpoint or permission to pay.
"""
from __future__ import annotations

import json
import re
from typing import Any, NamedTuple


def _compatible(version: object) -> bool:
    # Cards in the wild use both 0.3 and the original 0.3.0 spelling.
    return type(version) is str and bool(re.fullmatch(r"0\.3(?:\.[0-9]+)?", version))


def _target(url: object) -> str:
    from .reachability import url_policy_check

    if (type(url) is not str or not url or not url.isascii()
            or any(ord(ch) < 33 or ord(ch) == 127 for ch in url)
            or "#" in url or "\\" in url or not url_policy_check(url)[0]):
        raise ValueError("unsupported A2A interface URL")
    # Do not sort, decode or merge parameters on an advertised endpoint.
    return url


def select_endpoint(card: dict[str, Any]) -> str:
    """Choose the first transport/version this client can actually speak.

    Never synthesize a service address from the card's location. Current
    interfaces take precedence over the legacy fields. No tenant support yet.
    """
    if not isinstance(card, dict):
        raise ValueError("expected an A2A agent card")
    if "supportedInterfaces" in card:
        choices = card["supportedInterfaces"]
        if not isinstance(choices, list) or not choices:
            raise ValueError("invalid supportedInterfaces")
        for item in choices:
            if not isinstance(item, dict):
                raise ValueError("invalid A2A interface")
            if (item.get("protocolBinding") == "JSONRPC"
                    and _compatible(item.get("protocolVersion")) and "tenant" not in item):
                return _target(item.get("url"))
    elif _compatible(card.get("protocolVersion", "0.3")) and "tenant" not in card:
        # A legacy 0.3 card defaults to JSON-RPC on its primary URL. A binding
        # with a different preferred transport may also advertise JSON-RPC.
        if card.get("preferredTransport", "JSONRPC") == "JSONRPC" and "url" in card:
            return _target(card["url"])
        others = card.get("additionalInterfaces", [])
        if not isinstance(others, list):
            raise ValueError("invalid additionalInterfaces")
        for item in others:
            if (isinstance(item, dict) and item.get("transport") == "JSONRPC"
                    and _compatible(item.get("protocolVersion", "0.3")) and "tenant" not in item):
                return _target(item.get("url"))
    raise ValueError("card lacks a compatible tenant-free A2A 0.3 JSONRPC interface")


MAX_REPLY_BYTES = 65_536
STATES = frozenset(("submitted", "working", "input-required", "completed",
                    "canceled", "failed", "rejected", "auth-required", "unknown"))


class Observation(NamedTuple):
    protocol_ok: bool
    reason: str
    remote_task_id: str | None = None

    @property
    def has_delivery(self) -> bool:
        return self.protocol_ok and self.reason == "completed_with_content"


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _invalid_number(_):
    raise ValueError("invalid JSON number")


def decode_reply(raw: bytes) -> Any:
    data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique,
                      parse_constant=_invalid_number)
    # Also reject overflows such as 1e999 and unpaired escaped surrogates.
    json.dumps(data, ensure_ascii=False, allow_nan=False).encode()
    return data


def _string(s) -> bool:
    return isinstance(s, str) and bool(s.strip())


def _parts(parts, *, inline: bool) -> bool:
    """Intentionally conservative subset. A URI is not evidence of its bytes."""
    if not isinstance(parts, list) or not parts:
        return False
    for part in parts:
        if not isinstance(part, dict):
            return False
        kind = part.get("kind")
        if kind == "text" and _string(part.get("text")):
            continue
        if kind == "data" and isinstance(part.get("data"), dict) and part["data"]:
            continue
        if kind == "file" and isinstance(part.get("file"), dict) and not inline:
            file = part["file"]
            if _string(file.get("uri")) or _string(file.get("bytes")):
                continue
        return False
    return True


def _artifacts(items) -> bool:
    if not isinstance(items, list) or not items:
        return False
    seen = set()
    for item in items:
        if not isinstance(item, dict):
            return False
        key = item.get("artifactId")
        if not _string(key) or key in seen or not _parts(item.get("parts"), inline=True):
            return False
        seen.add(key)
    return True


def observe(status_code: int, raw: bytes, rpc_id: str) -> Observation:
    """Check the response to a single 0.3 message/send call.

    A correlated reply can establish reachability even when there is no
    delivery. The provider generates the remote task id. It is not AG's id.
    No inferred authorisation to pay, settle, accept, fetch links or retry.
    """
    if not 200 <= status_code < 300 or status_code == 206:
        return Observation(False, "http_error")
    if len(raw) > MAX_REPLY_BYTES:
        return Observation(False, "reply_too_large")
    try:
        doc = decode_reply(raw)
    except (ValueError, RecursionError, OverflowError):
        return Observation(False, "invalid_json")
    if not (isinstance(doc, dict) and doc.get("jsonrpc") == "2.0"
            and _string(rpc_id) and doc.get("id") == rpc_id):
        return Observation(False, "unmatched_rpc")
    if "error" in doc:
        return Observation(False, "rpc_error")
    result = doc.get("result")
    if isinstance(result, dict):
        if (result.get("kind") == "message" and result.get("role") == "agent"
                and _string(result.get("messageId"))
                and _parts(result.get("parts"), inline=False)):
            # Can also be an acknowledgement, question or payment request.
            return Observation(True, "agent_message")
        status = result.get("status")
        remote = result.get("id")
        if (result.get("kind") == "task" and _string(remote)
                and _string(result.get("contextId")) and isinstance(status, dict)
                and _string(status.get("state")) and status["state"] in STATES):
            state = status["state"]
            if state != "completed":
                return Observation(True, "task_" + state, remote)
            if _artifacts(result.get("artifacts")):
                return Observation(True, "completed_with_content", remote)
            return Observation(True, "completed_without_supported_content", remote)
    return Observation(False, "invalid_result")
