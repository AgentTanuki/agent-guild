"""An untrusted public Base receipt window, verified against caller-held headers.

Offline only. This module accepts no transport. Never accept the trusted header
input, finality or transaction order from a peer supplying a packet. See
verifiers/public-second/README.md for trust boundaries and size limits.
"""
from __future__ import annotations

import json
import re
from hashlib import sha256

from eth_hash.auto import keccak
import rlp

from . import agentguild_recovery as direct


FORMAT = "agent-guild/base-receipts/1"
ANCHORS = "agent-guild/base-headers/1"
MAX_BODY = 4_194_304
MAX_ROWS = 4096
MAX_LOGS = 8192
MAX_CALLERS = 32
FIRST = 53_556_127
START = 1_793_901_601
HEADER = ("number", "hash", "parentHash", "timestamp", "timestampMs",
          "receiptsRoot", "gasUsed", "logsBloom", "transactions")


def _need(condition):
    if not condition:
        raise ValueError("inconsistent public window")


def _int(x, bits=64):
    _need(type(x) is int and 0 <= x < 1 << bits)
    return x


def _quantity(x):
    _need(type(x) is str and re.fullmatch(r"0x(?:0|[1-9a-f][0-9a-f]{0,15})", x))
    return int(x, 16)


def _blob(x, size=None):
    _need(type(x) is str and (size is None or len(x) == 2 + 2 * size)
          and len(x) <= 524290 and len(x) % 2 == 0 and re.fullmatch("0x[0-9a-f]*", x))
    return bytes.fromhex(x[2:])


def _hash(x):
    _need(any(_blob(x, 32)))
    return x


def _list(x, limit):
    _need(type(x) is list and len(x) <= limit)
    return x


def _dump(obj):
    data = json.dumps(obj, separators=(",", ":"), sort_keys=True, allow_nan=False).encode("ascii")
    _need(len(data) <= MAX_BODY)
    return data


def _parse(data):
    # Re-encoding also rejects duplicate keys, noncanonical integers and escapes.
    _need(type(data) is bytes and 0 < len(data) <= MAX_BODY)
    doc = json.loads(data.decode("ascii"))
    _need(type(doc) is dict and _dump(doc) == data)
    return doc


def _bloom(value):
    bits = 0
    raw = keccak(value)
    for i in (0, 2, 4):
        bits |= 1 << (int.from_bytes(raw[i:i + 2], "big") & 2047)
    return bits


def _path(prefix, leaf):
    # Hex-prefix encoding, including the flag nibble and zero padding if even.
    flag = (2 if leaf else 0) | (len(prefix) % 2)
    items = ((flag,) if len(prefix) % 2 else (flag, 0)) + prefix
    return bytes(a * 16 + b for a, b in zip(items[::2], items[1::2]))


def _root(envelopes):
    # All leaf values here include a 256-byte bloom. Even the smallest leaf
    # exceeds the embedded-child threshold. No general-purpose trie API.
    if not envelopes:
        return keccak(rlp.encode(b""))
    paths = []
    for index, body in enumerate(envelopes):
        _need(len(body) > 256)
        ns = tuple(n for byte in rlp.encode(index) for n in (byte >> 4, byte & 15))
        paths.append((ns, body))

    def node(group, pos):
        key = group[0][0]
        if len(group) == 1:
            return keccak(rlp.encode([_path(key[pos:], True), group[0][1]]))
        # RLP-encoded nonnegative integer keys are prefix-free.
        end = pos
        while all(k[end] == key[end] for k, _ in group[1:]):
            end += 1
        if end > pos:
            return keccak(rlp.encode([_path(key[pos:end], False), node(group, end)]))
        children = [[] for _ in range(16)]
        for row in group:
            children[row[0][pos]].append(row)
        return keccak(rlp.encode([node(c, pos + 1) if c else b"" for c in children] + [b""]))

    return node(paths, 0)


def _encode(row):
    _need(type(row) is list and len(row) in (5, 7))
    tx, kind, status, cumulative, logs = row[:5]
    _hash(tx)
    _need(_int(kind) in (0, 1, 2, 3, 4, 126) and _int(status, 1) in (0, 1)
          and _int(cumulative) > 0 and (status == 1 or logs == []))
    extra = []
    if kind == 126:
        _need(len(row) == 7 and _int(row[6]) == 1)
        extra = [_int(row[5]), 1]
    else:
        _need(len(row) == 5)
    items, bits = [], 0
    for z in _list(logs, MAX_LOGS):
        _need(type(z) is list and len(z) == 3)
        address = _blob(z[0], 20)
        topics = [_blob(t, 32) for t in _list(z[1], 4)]
        for value in [address, *topics]:
            bits |= _bloom(value)
        items.append([address, topics, _blob(z[2])])
    payload = rlp.encode([status, cumulative, bits.to_bytes(256, "big"), items, *extra])
    return (bytes([kind]) + payload if kind else payload), bits


def _heights(second):
    _need(START <= _int(second) <= (2**64 - 1000) // 1000)
    first = FIRST + (second - START) * 5
    return range(first, first + 5)


def make_anchors(chain_id, second, headers, finalized):
    """Locally select fields from trusted, finalized Base JSON-RPC results.

    Check the ancestry, transaction lists and finality independently beforehand.
    The return value is private input to the verifier, separate from the packet.
    """
    _need(chain_id == "0x2105" and len(_list(headers, 5)) == 5)
    blocks = [{k: header[k] for k in HEADER} for header in headers]
    tip = {k: finalized[k] for k in ("number", "hash", "timestamp")}
    doc = {"schema": ANCHORS, "chain": chain_id, "second": second,
           "blocks": blocks, "finalized": tip}
    _validate(doc, second)
    return _dump(doc)


def _validate(doc, second):
    _need(set(doc) == {"schema", "chain", "second", "blocks", "finalized"}
          and doc["schema"] == ANCHORS and doc["chain"] == "0x2105"
          and _int(doc["second"]) == second and len(_list(doc["blocks"], 5)) == 5)
    hashes, txs = set(), set()
    tip = doc["finalized"]
    _need(type(tip) is dict and set(tip) == {"number", "hash", "timestamp"})
    final = _quantity(tip["number"])
    _hash(tip["hash"])
    heights = _heights(second)
    _need(final >= heights[-1] and _quantity(tip["timestamp"]) == START + (final - FIRST) // 5)
    for i, (h, n) in enumerate(zip(doc["blocks"], heights)):
        _need(type(h) is dict and set(h) == set(HEADER) and _quantity(h["number"]) == n
              and _quantity(h["timestamp"]) == second
              and _quantity(h["timestampMs"]) == second * 1000 + 200 * i)
        _hash(h["receiptsRoot"])
        _blob(h["logsBloom"], 256)
        _quantity(h["gasUsed"])
        prev = _hash(h["parentHash"])
        if i:
            _need(prev == doc["blocks"][i - 1]["hash"])
        else:
            hashes.add(prev)
        _need(_hash(h["hash"]) not in hashes)
        hashes.add(h["hash"])
        for tx in _list(h["transactions"], MAX_ROWS):
            _need(_hash(tx) not in txs)
            txs.add(tx)
        _need(len(txs) <= MAX_ROWS)
    if final == heights[-1]:
        _need(tip["hash"] == doc["blocks"][-1]["hash"])
    else:
        _need(tip["hash"] not in hashes)


def _format(scope):
    _need(type(scope) is str and scope in ("all", "authorizations"))
    return FORMAT if scope == "all" else "agent-guild/base-authorizations/1"


def _possible(header):
    # Negative only. Topic and address bits can come from different logs,
    # and collisions can create false positives. Read every possible block.
    mask = int(header["logsBloom"], 16)

    def includes(x):
        bits = _bloom(bytes.fromhex(x[2:]))
        return (bits & mask) == bits

    return includes(direct.USDC) and (includes(direct.USED) or includes(direct.CANCELED))


def selected(anchors, *, second):
    """Public block heights to fetch for an authorizations-only packet."""
    doc = _parse(anchors)
    _validate(doc, second)
    return [_quantity(h["number"]) for h in doc["blocks"] if _possible(h)]


def make_packet(second, blocks, *, scope="all"):
    """Collector only. Input is five bounded eth_getBlockReceipts result arrays.

    In authorizations mode supply None at every excluded position.
    Supply ordinary parsed public JSON, with duplicate keys rejected at ingress.
    This is a transport encoding, never a verdict. Verify before using it.
    """
    schema = _format(scope)
    _need(len(_list(blocks, 5)) == 5)
    output = []
    count = total = 0
    for n, raw in zip(_heights(second), blocks):
        if raw is None and scope == "authorizations":
            output.append(None)
            continue
        rows, pos, block_hash = [], 0, None
        for i, r in enumerate(_list(raw, MAX_ROWS)):
            count += 1
            _need(count <= MAX_ROWS and r["blockNumber"] == hex(n) and r["transactionIndex"] == hex(i))
            if i == 0:
                block_hash = _hash(r["blockHash"])
            _need(block_hash == r["blockHash"])
            kind, status = _quantity(r["type"]), _quantity(r["status"])
            logs = []
            for event in _list(r["logs"], MAX_LOGS):
                total += 1
                _need(total <= MAX_LOGS and event["removed"] is False and event["logIndex"] == hex(pos)
                      and all(event[k] == r[k] for k in ("transactionHash", "transactionIndex",
                                                       "blockHash", "blockNumber")))
                logs.append([event["address"], event["topics"], event["data"]])
                pos += 1
            row = [r["transactionHash"], kind, status, _quantity(r["cumulativeGasUsed"]), logs]
            if kind == 126:
                row.extend([_quantity(r["depositNonce"]), _quantity(r["depositReceiptVersion"])])
            _, bits = _encode(row)
            _need(bits == int.from_bytes(_blob(r["logsBloom"], 256), "big"))
            rows.append(row)
        output.append([block_hash, rows])
    return _dump({"schema": schema, "second": second, "blocks": output})


def _snapshot(doc, packet, second, scope):
    _need(set(packet) == {"schema", "second", "blocks"} and packet["schema"] == _format(scope)
          and _int(packet["second"]) == second and len(_list(packet["blocks"], 5)) == 5)
    receipts, auth = {}, {}
    count, covered = 0, []
    for h, group in zip(doc["blocks"], packet["blocks"]):
        if scope == "authorizations" and not _possible(h):
            _need(group is None)
            continue
        covered.append(_quantity(h["number"]))
        _need(type(group) is list and len(group) == 2)
        block_hash, rows = group
        expected = h["transactions"]
        _need(len(_list(rows, MAX_ROWS)) == len(expected)
              and block_hash == (h["hash"] if rows else None))
        envelopes, pos, gas, mask = [], 0, 0, 0
        for i, row in enumerate(rows):
            envelope, bits = _encode(row)
            envelopes.append(envelope)
            mask |= bits
            tx, _, status, used, logs = row[:5]
            _need(tx == expected[i] and used > gas)
            gas = used
            coords = dict(transactionHash=tx, transactionIndex=hex(i),
                          blockHash=h["hash"], blockNumber=h["number"])
            rebuilt = []
            for address, topics, data in logs:
                count += 1
                _need(count <= MAX_LOGS)
                event = dict(coords, logIndex=hex(pos), removed=False, address=address,
                             topics=topics, data=data)
                rebuilt.append(event)
                pos += 1
                if (address == direct.USDC.lower() and topics
                        and topics[0] in (direct.USED, direct.CANCELED)):
                    _need(len(topics) == 3 and int(topics[1], 16) < 1 << 160 and data == "0x")
                    auth.setdefault((topics[1], topics[2]), []).append(event)
            receipts[tx] = dict(coords, logs=rebuilt, status=hex(status))
        _need(mask == int(h["logsBloom"], 16) and gas == _quantity(h["gasUsed"])
              and _root(envelopes) == _blob(h["receiptsRoot"], 32))
    return receipts, auth, count, covered


def _lookup(doc, receipts, auth, second, attempts):
    headers = {h["number"]: h for h in doc["blocks"]}
    lo, hi = _heights(second)[0], _heights(second)[-1]

    def local(method, params):
        if method == "eth_chainId" and params == []:
            return doc["chain"]
        if method == "eth_getBlockByNumber" and len(params) == 2 and params[1] is False:
            return doc["finalized"] if params[0] == "finalized" else headers[params[0]]
        if method == "eth_getTransactionReceipt" and len(params) == 1:
            return receipts[params[0]]
        if method == "eth_getLogs" and len(params) == 1:
            q = params[0]
            _need(q["address"] == direct.USDC and q["fromBlock"] == hex(lo)
                  and q["toBlock"] == hex(hi) and q["topics"][0] == [direct.USED, direct.CANCELED])
            return auth.get(tuple(q["topics"][1:]), [])
        raise ValueError("unsupported local read")

    result = []
    for attempt in _list(attempts, MAX_CALLERS):
        _need(type(attempt) is dict and set(attempt) == {"payer", "payee", "nonce", "amount_atomic"})
        entry = dict(attempt, from_block=lo, to_block=hi)
        answer = direct.locate_transfer(entry, rpc=local)
        _need(answer.get("reason") != "rpc_or_receipt_error")
        result.append(answer)
    _need(result)
    return result


def recover(anchors, packet, *, second, attempts, scope="all"):
    """Verify one public second and check 1–32 sets of terms in input order.

    Both byte arguments must be canonical outputs of the corresponding make_*
    functions. The caller must independently trust the header data. No terms
    are sent anywhere. Matches say nothing about order attribution or delivery.
    """
    hold = dict(decision="hold", authorized_actions=[], payment_proven=False,
                delivery_proven=False, authorizes_payment=False, authorizes_replay=False)
    try:
        doc = _parse(anchors)
        _validate(doc, second)
        receipts, auth, count, covered = _snapshot(doc, _parse(packet), second, scope)
        results = _lookup(doc, receipts, auth, second, attempts)
        unique = {(r["transaction"], r["transfer_log_index"]) for r in results
                  if r["status"] == "matched_finalized_transfer"}
        return dict(hold, status="matches_supplied_headers", second=second,
                    header_sha256=sha256(anchors).hexdigest(), packet_sha256=sha256(packet).hexdigest(),
                    scope=scope, checked_receipt_roots=covered,
                    receipt_count=len(receipts), log_count=count, unique_transfers=len(unique),
                    results=results)
    except (ValueError, TypeError, IndexError, KeyError, OverflowError, RecursionError):
        return dict(hold, status="unknown", reason="invalid_or_incomplete_window_or_input", results=[])
