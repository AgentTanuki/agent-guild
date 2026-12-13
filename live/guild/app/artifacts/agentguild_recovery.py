"""Read-only Base USDC EIP-3009 nonce and transfer observations.

CLI: configure GUILD_X402_BASE_RPC and pass strict JSON on stdin. No AG calls.
The selected RPC sees the payer and nonce. Use only a trusted provider.
--locate checks a limited finalized range for the original authorization
and an adjacent transfer matching the buyer's independently retained terms.
No result verifies delivery or authorizes spending or replay.
"""
import http.client
import json
import os
import re
import sys
from urllib.parse import urlsplit

USDC = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"
SELECTOR = "0xe94a0102"  # authorizationState(address,bytes32)
USED = "0x98de503528ee59b575ef0c0a2576a82497bfc029a5685b209e9ec333479b10a5"
CANCELED = "0x1cdd46ff242716cdaa72d159d339a485b3438398348d68f09d7c8c0a59353d81"
TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
MAX_BLOCKS = 1800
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
            "authorizes_payment": False, "authorizes_replay": False, **details}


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


def _locator_input(entry):
    fields = {"payer", "nonce", "payee", "amount_atomic", "from_block", "to_block"}
    if type(entry) is not dict or set(entry) != fields:
        raise ValueError("expected only the six locator fields")
    for key in ("payer", "payee"):
        value = entry[key]
        if (type(value) is not str or not re.fullmatch("0x[0-9a-fA-F]{40}", value)
                or int(value, 16) == 0):
            raise ValueError("invalid address")
    payer, payee = (entry[k].lower() for k in ("payer", "payee"))
    nonce, amount = entry["nonce"], entry["amount_atomic"]
    if (payer == payee or type(nonce) is not str
            or not re.fullmatch("0x[0-9a-fA-F]{64}", nonce)):
        raise ValueError("invalid nonce or self-transfer")
    if (type(amount) is not str or not re.fullmatch("[1-9][0-9]{0,77}", amount)
            or int(amount) >= 2**256):
        raise ValueError("positive atomic decimal string required")
    start, end = entry["from_block"], entry["to_block"]
    if (type(start) is not int or type(end) is not int or not 0 < start <= end < 2**64
            or end - start >= MAX_BLOCKS):
        raise ValueError("expected one bounded block range")
    return ("0x" + payer[2:].zfill(64), nonce.lower(), "0x" + payee[2:].zfill(64),
            int(amount), start, end)


def _hash(value):
    if (type(value) is not str or not re.fullmatch("0x[0-9a-fA-F]{64}", value)
            or int(value, 16) == 0):
        raise ValueError("invalid hash")
    return value.lower()


def _index(value):
    return 0 if value == "0x0" else _quantity(value)


def _event(log, tx, block, number, position):
    if (log["removed"] is not False or _hash(log["transactionHash"]) != tx
            or _hash(log["blockHash"]) != block or _quantity(log["blockNumber"]) != number
            or _index(log["transactionIndex"]) != position or type(log["topics"]) is not list):
        raise ValueError("inconsistent log coordinates")
    return (_index(log["logIndex"]), log["address"].lower(),
            tuple(t.lower() for t in log["topics"]), log["data"].lower())


def _locate(rpc, payer, nonce, payee, amount, start, end):
    if _quantity(rpc("eth_chainId", [])) != 8453:
        return _result("unknown", reason="wrong_chain")
    final = _block(rpc, "finalized")
    end = min(end, final["number"])
    if start > end:
        return _result("unknown", reason="window_not_finalized")
    hits = rpc("eth_getLogs", [{"address": USDC, "fromBlock": hex(start),
                                "toBlock": hex(end), "topics": [[USED, CANCELED], payer, nonce]}])
    if type(hits) is not list:
        raise ValueError("invalid log response")
    if not hits:
        return _result("unknown", reason="no_match_in_finalized_window", searched_through=end)
    if len(hits) != 1:
        return _result("conflict", reason="ambiguous_authorization")
    hit = hits[0]
    tx, block = _hash(hit["transactionHash"]), _hash(hit["blockHash"])
    number, position = _quantity(hit["blockNumber"]), _index(hit["transactionIndex"])
    auth = _event(hit, tx, block, number, position)
    if (not start <= number <= end or auth[1] != USDC.lower() or auth[3] != "0x"
            or auth[2] not in ((USED, payer, nonce), (CANCELED, payer, nonce))):
        return _result("conflict", reason="unexpected_authorization")

    receipt = rpc("eth_getTransactionReceipt", [tx])
    if (receipt["status"] != "0x1" or _hash(receipt["transactionHash"]) != tx
            or _hash(receipt["blockHash"]) != block or _quantity(receipt["blockNumber"]) != number
            or _index(receipt["transactionIndex"]) != position or type(receipt["logs"]) is not list):
        return _result("conflict", reason="receipt_mismatch")
    canonical = rpc("eth_getBlockByNumber", [hex(number), False])
    if (_quantity(canonical["number"]) != number or _hash(canonical["hash"]) != block
            or type(canonical["transactions"]) is not list
            or _hash(canonical["transactions"][position]) != tx
            or (number == final["number"] and block != final["hash"])):
        return _result("conflict", reason="block_mismatch")
    logs = [_event(row, tx, block, number, position) for row in receipt["logs"]]
    if any(b[0] != a[0] + 1 for a, b in zip(logs, logs[1:])):
        return _result("conflict", reason="log_order")
    # Deliberately limited to simple direct USDC payments. Don't infer a
    # match from two unrelated events in a routed or batched transaction.
    asset_logs = [log for log in logs if log[1] == USDC.lower()]
    if not asset_logs or asset_logs[0] != auth:
        return _result("conflict", reason="authorization_mismatch")
    evidence = dict(network="eip155:8453", asset=USDC, transaction=tx, block_number=number,
                    block_hash=block, authorization_log_index=auth[0],
                    finalized_through=final["number"])
    if auth[2][0] == CANCELED:
        if len(asset_logs) != 1:
            return _result("conflict", reason="complex_cancellation")
        return _result("cancellation_observed", **evidence)
    expected = (auth[0]+1, USDC.lower(), (TRANSFER, payer, payee), f"0x{amount:064x}")
    if asset_logs != [auth, expected]:
        return _result("conflict", reason="transfer_mismatch_or_complex_receipt")
    return _result("matched_finalized_transfer", transfer_log_index=expected[0], **evidence)


def locate_transfer(entry, rpc=None):
    """Locate one direct Base USDC authorization without a transaction hash.

    Retain payer, nonce, payee and amount_atomic independently from the original
    authorization. Supply an inclusive range of at most 1800 blocks around the
    attempt. Untrusted RPCs can lie. Missing evidence never implies nonpayment.
    """
    parsed = _locator_input(entry)
    try:
        return _locate(_rpc if rpc is None else rpc, *parsed)
    except Exception:
        return _result("unknown", reason="rpc_or_receipt_error")


def main():
    try:
        raw = sys.stdin.buffer.read(MAX_INPUT + 1)
        if len(raw) > MAX_INPUT or sys.argv[1:] not in ([], ["--locate"]):
            raise ValueError("use stdin")
        request = _strict_json(raw)
        if sys.argv[1:]:
            observation = locate_transfer(request)
            print(json.dumps(observation, separators=(",", ":")))
            return int(observation["status"] not in ("matched_finalized_transfer", "cancellation_observed"))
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
