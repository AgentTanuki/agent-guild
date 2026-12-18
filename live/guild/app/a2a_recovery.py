"""A2A adapter for the free, redacted x402 reconciliation contract."""
import json
import re
import uuid

from fastapi import Request
from fastapi.responses import JSONResponse

from . import abuse, callerproof, recovery

EXAMPLE = (
    '{"skill":"guild.recover","args":{"attempts":[{"purchase":1,"terms":1,'
    '"authorization":1,"settlement":"unknown","delivered":false}]}}')

_SKILLS = ("skill", "skillId", "skill_id", "id")
_ARGS = ("args", "arguments", "input", "params", "parameters")
_HEADERS = ("payment-signature", "x-payment", "authorization", "x-api-key",
            callerproof.HTTP_HEADER)
_PRIVATE = {"Cache-Control": "private, no-store"}
_ERROR = ("Free guild.recover requires a single text part with 1-32 redacted "
          "attempts. Omit credentials, payments, task IDs and metadata. "
          "See /.well-known/mcp/payment-recovery-server-card.json")


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Repeated field")
    return obj


def _target(item):
    return isinstance(item, dict) and any(
        isinstance(item.get(k), str) and item[k].strip().lower() == "guild.recover"
        for k in _SKILLS)


def _matches(text):
    if not isinstance(text, str) or not text.lstrip().startswith("{"):
        return False
    # A malformed recovery request must never reach the generic query log
    # or be mistaken for a payment task. Accept escaped JSON spelling too.
    if "guild.recover" not in text.lower() and "\\" not in text:
        return False
    try:
        # Preserve repeated selectors for routing. The strict parser below
        # rejects the whole call if any field occurs twice.
        pairs = json.loads(text, object_pairs_hook=list)
    except (ValueError, RecursionError):
        return bool(re.search(
            r'"(?:skill|skillId|skill_id|id)"\s*:\s*"\s*guild\.recover\b', text, re.I))
    return any(_target({key: val}) for key, val in pairs)


def _parse(text):
    item = json.loads(text, object_pairs_hook=_unique)
    if not isinstance(item, dict):
        raise ValueError("Expected a skill object")
    skill, = (k for k in _SKILLS if k in item)
    if not _target(item):
        raise ValueError("Ambiguous skill")
    del item[skill]
    if any(k in item for k in _ARGS):
        key, = item
        item = item[key]
    return recovery.Request.model_validate(item)


def try_message(request: Request, params: dict, rpc_id) -> JSONResponse | None:
    """Handle explicit recovery before proof consumption or settlement."""
    message = params.get("message")
    if not isinstance(message, dict):
        return None
    parts = message.get("parts")
    if not isinstance(parts, list):
        return None
    texts = [p["text"] for p in parts if isinstance(p, dict) and isinstance(p.get("text"), str)]
    if not (any(map(_matches, texts))
            or (len(texts) > 1 and _matches(" ".join(texts)))
            or any(isinstance(p, dict) and _target(p.get("data")) for p in parts)):
        return None
    abuse.guard(request, "read_burst")
    try:
        if type(rpc_id) not in (int, str, type(None)):
            rpc_id = None
            raise ValueError("Invalid request id")
        part, = parts
        config = params.get("configuration", {})
        if (part.get("kind", part.get("type")) != "text"
                or set(part) not in ({"kind", "text"}, {"type", "text"})
                or message.get("kind", "message") != "message"
                or message.get("role", "user") != "user"
                or set(message) - {"kind", "role", "parts", "messageId"}
                or set(params) - {"message", "configuration"}
                or not isinstance(config, dict)
                or set(config) - {"acceptedOutputModes", "blocking", "historyLength"}
                or any(key in request.headers for key in _HEADERS)):
            raise ValueError("Mixed call")
        data = _parse(part["text"])
    except (ValueError, TypeError, RecursionError):
        # Pydantic diagnostics may contain arbitrary rejected strings.
        return JSONResponse({"jsonrpc": "2.0", "id": rpc_id,
                             "error": {"code": -32602, "message": _ERROR}},
                            headers=_PRIVATE)
    result = recovery.reconcile(data.attempts,
                                recipient_requires_provenance=data.recipient_requires_provenance)
    reply = {"kind": "message", "role": "agent", "messageId": str(uuid.uuid4()),
             "parts": [{"kind": "text", "text": json.dumps(result)}]}
    return JSONResponse({"jsonrpc": "2.0", "id": rpc_id, "result": reply},
                        headers=_PRIVATE)
