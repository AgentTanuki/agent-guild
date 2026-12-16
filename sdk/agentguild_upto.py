"""Local, read-only matching for x402 'upto' Permit2 settle on Base.

Pass trusted, independently recorded orders and two complete snapshots to
compare(), or inject two existing read-only JSON-RPC clients into observe().
The CLI is offline. Nothing here handles a wallet, signs, pays or retries.
"""
import hashlib
import json
import re
import sys

BASE = "0x2105"
PROXY = "0x4020a4f3b7b90cca423b9fabcc0ce57c6c240002"
USDC = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"
OPG = "0xfbc2051ae2265686a469421b2c5a2d5462fbf5eb"
SETTLE = "0xff11e7b4"
SETTLED = "0x97088ec3606cfe8cc112180570d03fcde05f9b8e1bfef8e27784eaf5dd5691b6"
TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
NAMES = ("token", "cap", "nonce", "deadline", "payer", "pay_to", "facilitator", "valid_after")
SCHEMA = "agent-guild/upto-payment/v1"
LIMIT = 32
MAX_INPUT = 1_048_576


def _check(test):
    if not test:
        raise ValueError("unsupported or incomplete evidence")


def _keys(row, names):
    _check(type(row) is dict and set(row) == set(names))


def _bytes(value, size):
    _check(type(value) is str and len(value) == size * 2 + 2)
    _check(re.fullmatch("0x[0-9a-fA-F]+", value))
    return value.lower()


def _address(value):
    value = _bytes(value, 20)
    _check(int(value, 16) != 0)
    return value


def _hash(value):
    value = _bytes(value, 32)
    _check(int(value, 16) != 0)
    return value


def _decimal(value):
    _check(type(value) is str and re.fullmatch("0|[1-9][0-9]{0,77}", value))
    n = int(value)
    _check(n < 2**256)
    return n


def _quantity(value):
    _check(type(value) is str and re.fullmatch("0x(?:0|[1-9a-f][0-9a-f]{0,15})", value))
    return int(value, 16)


def _terms(row):
    _keys(row, NAMES)
    token, payer, pay_to, facilitator = (
        _address(row[k]) for k in ("token", "payer", "pay_to", "facilitator")
    )
    cap, nonce, deadline, start = (
        _decimal(row[k]) for k in ("cap", "nonce", "deadline", "valid_after")
    )
    _check(token in (USDC, OPG) and cap > 0 and start <= deadline and deadline > 0)
    _check(payer != pay_to and PROXY not in (payer, pay_to) and token not in (payer, pay_to))
    return token, cap, nonce, deadline, payer, pay_to, facilitator, start


def _order(row):
    _check(type(row) is dict and row.get("network") == "eip155:8453")
    _keys(row, (*NAMES, "network"))
    return _terms({k: row[k] for k in NAMES})


def _key(terms):
    # The Permit2 unordered nonce belongs to the owner, even across tokens.
    return terms[4], terms[2]


def _unpack(fields):
    data = bytes.fromhex(_bytes(fields, 288)[2:])
    words = [int.from_bytes(data[i:i+32], "big") for i in range(0, 288, 32)]

    def addr(index):
        _check(words[index] < 2**160)
        return f"0x{words[index]:040x}"

    terms = _terms(dict(token=addr(0), cap=str(words[1]), nonce=str(words[2]),
                        deadline=str(words[3]), payer=addr(5), pay_to=addr(6),
                        facilitator=addr(7), valid_after=str(words[8])))
    _check(0 < words[4] <= terms[1])
    return terms, words[4]


def project(tx):
    """Project an already public transaction in memory, dropping all signatures."""
    _check(type(tx) is dict and tx["value"] == "0x0")
    _check(tx.get("chainId", BASE) == BASE and _address(tx["to"]) == PROXY)
    raw = tx["input"]
    _check(type(raw) is str and 778 <= len(raw) <= 17648 and raw[:10].lower() == SETTLE)
    _check(re.fullmatch(r"0x(?:[0-9a-fA-F]{2})+", raw))
    data = bytes.fromhex(raw[10:])
    size = int.from_bytes(data[320:352], "big")
    _check(int.from_bytes(data[288:320], "big") == 320 and 0 < size <= 8192)
    end = 352 + ((size + 31) // 32) * 32
    _check(len(data) >= end and not any(data[352+size:end]))
    # Optional ERC-8021 schema 2 envelope. Its content is opaque, never an
    # order link. Retain a digest covering the full input, including this tail.
    tail = data[end:]
    if tail:
        _check(19 < len(tail) <= 275 and tail[-17:] == bytes.fromhex("02" + "8021"*8))
        _check(int.from_bytes(tail[-19:-17], "big") == len(tail) - 19)
    return dict(tx=_hash(tx["hash"]), sender=_address(tx["from"]), contract=PROXY,
                block=tx["blockNumber"], block_hash=_hash(tx["blockHash"]),
                index=tx["transactionIndex"], selector=SETTLE, fields="0x"+data[:288].hex(),
                input_sha=hashlib.sha256(bytes.fromhex(raw[2:])).hexdigest())


def _block(row):
    _check(type(row) is dict)
    return _quantity(row["number"]), _hash(row["hash"]), _quantity(row["timestamp"])


def _identity(row):
    return (_hash(row["transactionHash"]), _quantity(row["transactionIndex"]),
            _hash(row["blockHash"]), _quantity(row["blockNumber"]))


def _topic(address):
    return "0x" + "0" * 24 + address[2:]


def _entry(row, head):
    _keys(row, ("block", "transaction", "receipt"))
    tx, r = row["transaction"], row["receipt"]
    _keys(tx, ("tx", "sender", "contract", "block", "block_hash", "index",
               "selector", "fields", "input_sha"))
    _check(tx["selector"] == SETTLE and _address(tx["contract"]) == PROXY)
    _check(type(tx["input_sha"]) is str and re.fullmatch("[0-9a-f]{64}", tx["input_sha"]))
    terms, amount = _unpack(tx["fields"])
    token, cap, nonce, deadline, owner, recipient, facilitator, valid_after = terms
    height, anchor, timestamp = _block(row["block"])
    _check(0 < height < head[0] and anchor != head[1] and 0 < timestamp <= head[2])
    _check(valid_after <= timestamp <= deadline)
    _check(_address(tx["sender"]) == facilitator == _address(r["from"]))
    _check(_address(r["to"]) == PROXY and r["status"] == "0x1")
    tx_id = (_hash(tx["tx"]), _quantity(tx["index"]), anchor, height)
    _check(_hash(tx["block_hash"]) == anchor and _quantity(tx["block"]) == height)
    _check(_identity(r) == tx_id and type(r["logs"]) is list and len(r["logs"]) == 2)
    transfer, settled = r["logs"]
    for event in (transfer, settled):
        _check(event["removed"] is False and _identity(event) == tx_id)
        _check(type(event["topics"]) is list)
        if "blockTimestamp" in event:
            _check(_quantity(event["blockTimestamp"]) == timestamp)
    index = _quantity(transfer["logIndex"])
    _check(index + 1 == _quantity(settled["logIndex"]))
    _check(_address(transfer["address"]) == token and
           [_bytes(x, 32) for x in transfer["topics"]] == [TRANSFER, _topic(owner), _topic(recipient)])
    _check(int(_bytes(transfer["data"], 32), 16) == amount)
    _check(_address(settled["address"]) == PROXY and settled["topics"] == [SETTLED] and settled["data"] == "0x")
    return terms, amount, tx_id, index, timestamp, tx["input_sha"]


def _snapshot(view):
    _keys(view, ("chain_id", "finalized", "settlements"))
    _check(view["chain_id"] == BASE)
    head = _block(view["finalized"])
    _check(type(view["settlements"]) is list and len(view["settlements"]) <= LIMIT)
    events, hashes, positions, blocks = {}, set(), set(), {}
    for row in view["settlements"]:
        info = _entry(row, head)
        key = _key(info[0])
        tx, ordinal, anchor, block = info[2]
        index = info[3]
        _check(key not in events and tx not in hashes)
        _check(blocks.setdefault(block, (anchor, info[4])) == (anchor, info[4]))
        _check(all(item not in positions for item in
                   (("tx", block, ordinal), ("log", block, index), ("log", block, index+1))))
        positions.update((("tx", block, ordinal), ("log", block, index), ("log", block, index+1)))
        hashes.add(tx)
        events[key] = info
    by_height = [blocks[n] for n in sorted(blocks)]
    _check(len({anchor for anchor, _ in by_height}) == len(blocks))
    _check(all(a[1] <= b[1] for a, b in zip(by_height, by_height[1:])))
    return events


def _result(status, results=None):
    return dict(schema=SCHEMA, status=status, results=results or [], authorizes_payment=False,
                authorizes_replay=False, authorizes_booking=False, proves_delivery=False)


def _orders(rows):
    _check(type(rows) is list and 0 < len(rows) <= LIMIT)
    return [_order(row) for row in rows]


def compare(packet):
    """Match independent local authorizations to agreed observations. Never book."""
    try:
        _keys(packet, ("orders", "first", "second"))
        orders = _orders(packet["orders"])
        left, right = _snapshot(packet["first"]), _snapshot(packet["second"])
        _check(left == right)
        a, b = sorted(_block(packet[k]["finalized"]) for k in ("first", "second"))
        _check(a == b if a[0] == b[0] else a[1] != b[1] and a[2] <= b[2])
        keys = [_key(terms) for terms in orders]
        results = []
        for position, terms in enumerate(orders):
            key = keys[position]
            match = left.get(key)
            if keys.count(key) != 1:
                result = dict(outcome="shared_authorization")
            elif match is None:
                result = dict(outcome="unobserved")
            elif terms != match[0]:
                result = dict(outcome="terms_conflict")
            else:
                amount = match[1]
                result = dict(outcome="settlement_observed", amount_atomic=str(amount),
                              unused_ceiling_atomic=str(terms[1]-amount),
                              token=terms[0], transaction=match[2][0], log_index=match[3])
            results.append(dict(order_index=position, **result))
        return _result("comparison_only", results)
    except (ValueError, TypeError, KeyError, IndexError, OverflowError):
        return _result("hold_batch")


def observe(orders, hashes, first, second):
    """Read two caller-chosen JSON-RPC providers. Pass only possible direct settles."""
    try:
        _orders(orders)
        _check(callable(first) and callable(second) and first is not second)
        _check(type(hashes) is list and 0 < len(hashes) <= LIMIT)
        ids = [_hash(tx) for tx in hashes]
        _check(len(set(ids)) == len(ids))

        def capture(reader):
            _check(reader("eth_chainId", []) == BASE)
            final = reader("eth_getBlockByNumber", ["finalized", False])
            _block(final)
            rows = []
            for key in ids:
                tx = project(reader("eth_getTransactionByHash", [key]))
                _check(tx["tx"] == key and _quantity(tx["block"]) < _block(final)[0])
                receipt = reader("eth_getTransactionReceipt", [key])
                block = reader("eth_getBlockByNumber", [tx["block"], False])
                rows.append(dict(transaction=tx, receipt=receipt, block=block))
            return dict(chain_id=BASE, finalized=final, settlements=rows)

        return compare(dict(orders=orders, first=capture(first), second=capture(second)))
    except Exception:
        # Unavailable, incomplete or inconsistent data cannot clear the purchase.
        return _result("hold_batch")


def locate(orders, start, end, first, second):
    """Look for direct proxy settlements within at most 100 final Base blocks.

    Readers receive the proxy address, public event topic and range. The
    owner's address, nonce and original purchase terms stay local.
    """
    try:
        _orders(orders)
        _check(type(start) is int and type(end) is int and 0 < start <= end < 2**64)
        _check(end - start < 100 and callable(first) and callable(second) and first is not second)

        def candidates(reader):
            _check(reader("eth_chainId", []) == BASE)
            tip = _block(reader("eth_getBlockByNumber", ["finalized", False]))
            _check(tip[0] > end)
            flt = dict(address=PROXY, topics=[SETTLED], fromBlock=hex(start), toBlock=hex(end))
            events = reader("eth_getLogs", [flt])
            _check(type(events) is list and 0 < len(events) <= LIMIT)
            found = {}
            for event in events:
                _check(_address(event["address"]) == PROXY and event["removed"] is False)
                _check(event["topics"] == [SETTLED] and event["data"] == "0x")
                key, pos, anchor, height = _identity(event)
                _check(start <= height <= end and key not in found)
                found[key] = pos, anchor, height, _quantity(event["logIndex"])
            return found

        hints = candidates(first)
        _check(hints == candidates(second))

        def checked(reader):
            def read(op, args):
                row = reader(op, args)
                if op == "eth_getTransactionReceipt":
                    event = row["logs"][-1]
                    key, pos, anchor, height = _identity(event)
                    _check(key == args[0])
                    _check(hints[key] == (pos, anchor, height, _quantity(event["logIndex"])))
                return row
            return read

        return observe(orders, sorted(hints), checked(first), checked(second))
    except Exception:
        return _result("hold_batch")


def _unique(pairs):
    row = dict(pairs)
    _check(len(row) == len(pairs))
    return row


def _invalid(_):
    raise ValueError("JSON constant")


def main():
    result = _result("hold_batch")
    try:
        raw = sys.stdin.buffer.read(MAX_INPUT + 1)
        _check(len(raw) <= MAX_INPUT)
        result = compare(json.loads(raw.decode("utf-8"), object_pairs_hook=_unique, parse_constant=_invalid))
    except (ValueError, OverflowError, RecursionError, OSError):
        pass
    print(json.dumps(result, separators=(",", ":")))
    return 2 if result["status"] == "hold_batch" else 0


if __name__ == "__main__":
    sys.exit(main())
