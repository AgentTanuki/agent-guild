"""Read-only Base USDC EIP-3009 nonce observations. Never authorizes a transfer.

CLI: configure GUILD_X402_BASE_RPC and pass strict JSON on stdin. No AG calls.
The selected RPC sees the payer and nonce. Use only a trusted provider.
"""
import http.client
import json
import os
import re
import sys
from urllib.parse import urlsplit

USDC = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"
SELECTOR = "0xe94a0102"  # authorizationState(address,bytes32)
MAX_BATCH = 20
MAX_INPUT = 16_384
MAX_RESPONSE = 2_097_152


def _strict_json(data):
    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("duplicate field")
        return obj

    def invalid(_):
        raise ValueError("invalid JSON constant")

    return json.loads(data.decode("utf-8"), object_pairs_hook=unique, parse_constant=invalid)


def _parse(entry):
    if type(entry) is not dict or set(entry) != {"payer", "nonce", "validBefore"}:
        raise ValueError("expected payer, nonce and validBefore only")
    payer, nonce, deadline = entry["payer"], entry["nonce"], entry["validBefore"]
    if (not isinstance(payer, str) or not re.fullmatch(r"0x[0-9a-fA-F]{40}", payer)
            or int(payer, 16) == 0 or not isinstance(nonce, str)
            or not re.fullmatch(r"0x[0-9a-fA-F]{64}", nonce)):
        raise ValueError("invalid address or bytes32 nonce")
    if type(deadline) is str and re.fullmatch(r"[1-9][0-9]{0,77}", deadline):
        deadline = int(deadline)
    if type(deadline) is not int or not 0 < deadline < 2**256:
        raise ValueError("invalid validBefore")
    return payer.lower(), nonce.lower(), deadline


def _rpc(method, params):
    # Direct HTTPS only. No redirects, environment proxies or endpoint from stdin.
    url = urlsplit(os.environ.get("GUILD_X402_BASE_RPC", ""))
    if url.scheme != "https" or not url.hostname or url.username is not None or url.fragment:
        raise ValueError("trusted HTTPS RPC required")
    path = (url.path or "/") + ("?" + url.query if url.query else "")
    conn = http.client.HTTPSConnection(url.hostname, url.port, timeout=8)
    try:
        payload = {"jsonrpc": "2.0", "method": method, "params": params, "id": 1}
        conn.request("POST", path, json.dumps(payload), {"Content-Type": "application/json"})
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError("RPC unavailable")
        body = response.read(MAX_RESPONSE + 1)
        if len(body) > MAX_RESPONSE:
            raise ValueError("RPC reply too large")
        reply = _strict_json(body)
        if (not isinstance(reply, dict) or reply.get("jsonrpc") != "2.0"
                or type(reply.get("id")) is not int or reply["id"] != 1 or "error" in reply):
            raise ValueError("invalid RPC reply")
        return reply["result"]
    finally:
        conn.close()


def _quantity(value):
    if not isinstance(value, str) or not re.fullmatch(r"0x[1-9a-fA-F][0-9a-fA-F]{0,63}", value):
        raise ValueError("expected positive hex quantity")
    return int(value, 16)


def _block(rpc, tag):
    block = rpc("eth_getBlockByNumber", [tag, False])
    h = block["hash"]
    if not isinstance(h, str) or not re.fullmatch(r"0x[0-9a-fA-F]{64}", h) or int(h, 16) == 0:
        raise ValueError("missing or invalid block hash")
    return {"hash": h.lower(), "number": _quantity(block["number"]),
            "timestamp": _quantity(block["timestamp"])}


def _state(rpc, block, payer, nonce):
    data = SELECTOR + payer[2:].rjust(64, "0") + nonce[2:]
    result = rpc("eth_call", [{"to": USDC, "data": data},
                              {"blockHash": block["hash"], "requireCanonical": True}])
    if result not in ("0x" + "0" * 64, "0x" + "0" * 63 + "1"):
        raise ValueError("expected ABI boolean")
    return result.endswith("1")


def _result(status, **details):
    return {"status": status, "payment_proven": False, "delivery_proven": False,
            "authorizes_payment": False, **details}


def check_authorizations(entries, rpc=None):
    """Observe 1–20 authorizations in input order. Invalid batches raise ValueError.

    rpc(method, params) must return the decoded JSON-RPC result or raise.
    No signature or transfer hash is needed. Expiry is conditional on the
    original deadline supplied by the caller, which this tool cannot verify.
    """
    if type(entries) is not list or not 1 <= len(entries) <= MAX_BATCH:
        raise ValueError("expected 1–20 authorizations")
    parsed = [_parse(entry) for entry in entries]  # validate all before any RPC
    if len({(payer, nonce) for payer, nonce, _ in parsed}) != len(parsed):
        raise ValueError("duplicate payer and nonce")
    if rpc is None:
        rpc = _rpc

    def all_results(status, reason):
        return [_result(status, reason=reason) for _ in parsed]

    try:
        if _quantity(rpc("eth_chainId", [])) != 8453:
            return all_results("unknown", "wrong_chain")
        final, head = _block(rpc, "finalized"), _block(rpc, "latest")
    except Exception:
        return all_results("unknown", "rpc_or_block_error")
    if (head != final and (head["number"] <= final["number"]
                           or head["timestamp"] <= final["timestamp"]
                           or head["hash"] == final["hash"])):
        return all_results("conflict", "inconsistent_blocks")

    results = []
    for payer, nonce, deadline in parsed:
        try:
            older = _state(rpc, final, payer, nonce)
            newer = _state(rpc, head, payer, nonce)
        except Exception:
            results.append(_result("unknown", reason="nonce_state_unavailable"))
            continue
        if (older and not newer) or (head == final and older != newer):
            status = "conflict"
        elif older:
            status = "consumed_finalized"
        elif newer:
            status = "consumed_pending"
        elif final["timestamp"] > deadline:
            status = "unused_after_expiry"
        else:
            status = "unused_pending"
        results.append(_result(status, finalized={**final, "consumed": older},
                               latest={**head, "consumed": newer}))
    return results


def check_authorization(entry, rpc=None):
    """Single-entry equivalent of check_authorizations."""
    return check_authorizations([entry], rpc)[0]


def main():
    try:
        raw = sys.stdin.buffer.read(MAX_INPUT + 1)
        if len(raw) > MAX_INPUT or len(sys.argv) != 1:
            raise ValueError("use stdin")
        request = _strict_json(raw)
        batch = isinstance(request, list)
        results = check_authorizations(request if batch else [request])
    except (ValueError, RecursionError, OSError):
        print(json.dumps(_result("unknown", reason="invalid_input")))
        return 2
    print(json.dumps(results if batch else results[0], separators=(",", ":")))
    return int(any(r["status"] not in ("consumed_finalized", "unused_after_expiry")
                   for r in results))


if __name__ == "__main__":
    sys.exit(main())
