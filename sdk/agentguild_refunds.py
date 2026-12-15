"""Offline, read-only Base USDC comparison for one payer. Python 3.10+.

Keep the input and output private. Supply two trusted, independently obtained
finalized RPC views. Only the caller can authenticate order-to-return links.
Compare the entire retained batch again after an update. Never add snapshots
together or let this module authorize spending, retries or order closure.
"""

from collections import defaultdict
import re

USDC = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"
TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
NOTICES = ("reported", "wallet_pending", "account_credit", "unused_balance", "wallet_transfer")


def _check(ok):
    if not ok:
        raise ValueError("invalid or conflicting refund evidence")


def _keys(obj, fields):
    _check(type(obj) is dict and set(obj) == set(fields.split()))


def _list(rows, maximum):
    _check(type(rows) is list and len(rows) <= maximum)
    return rows


def _hex(s, digits):
    _check(type(s) is str and re.fullmatch(r"0x[0-9a-fA-F]{%d}" % digits, s)
           and int(s, 16) > 0)
    return s.lower()


def _number(s):
    _check(type(s) is str and re.fullmatch(r"0x(?:0|[1-9A-Fa-f][A-Fa-f0-9]{0,15})", s))
    return int(s, 16)


def _amount(s):
    _check(type(s) is str and re.fullmatch("[1-9][0-9]{0,77}", s) and int(s) < 2**256)
    return int(s)


def _ref(tx, log):
    _check(type(log) is int and 0 <= log < 2**64)
    return _hex(tx, 64), log


def _order(row):
    _check(type(row) is dict)
    n = row["order"]
    _check(type(n) is int and 1 <= n <= 32)
    return n


def _header(b):
    height = _number(b["number"])
    ts = _number(b["timestamp"])
    _check(height and ts)
    return height, _hex(b["hash"], 64), ts


def _address(topic):
    word = _hex(topic, 64)
    _check(word[2:26] == "0" * 24)
    return "0x" + word[26:]


def _payload(log):
    """Compare the full receipt's event sequence, including unrelated logs."""
    data = log["data"]
    _check(type(data) is str and len(data) <= 2 + 2 * 1_048_576 and len(data) % 2 == 0
           and re.fullmatch(r"0x[0-9a-fA-F]*", data))
    topics = _list(log["topics"], 4)
    _check(all(type(t) is str and re.fullmatch(r"0x[0-9a-fA-F]{64}", t) for t in topics))
    return _hex(log["address"], 40), tuple(t.lower() for t in topics), data.lower()


def _events(view, wanted):
    _keys(view, "chain final blocks receipts")
    _check(_number(view["chain"]) == 8453)
    final, tip, cutoff = _header(view["final"])
    blocks, hashes, located = {}, set(), set()
    for block in _list(view["blocks"], 96):
        h, digest, ts = _header(block)
        _check(h not in blocks and digest not in hashes)
        _check((h < final and ts < cutoff and digest != tip)
               or (h, digest, ts) == (final, tip, cutoff))
        _check(("transactions" in block) != ("positions" in block))
        if "transactions" in block:
            txs = _list(block["transactions"], 65536)
            positions = {str(i): _hex(tx, 64) for i, tx in enumerate(txs)}
        else:
            raw = block["positions"]
            _check(type(raw) is dict and len(raw) <= 65536)
            _check(all(type(i) is str and re.fullmatch(r"0|[1-9][0-9]{0,19}", i)
                       and int(i) < 2**64 for i in raw))
            positions = {i: _hex(tx, 64) for i, tx in raw.items()}
        for tx in positions.values():
            _check(tx not in located)
            located.add(tx)
        blocks[h] = digest, ts, positions
        hashes.add(digest)
    times = [blocks[h][1] for h in sorted(blocks)]
    _check(times == sorted(set(times)))
    events, sequence, seen, slots = {}, {}, set(), set()
    required = {tx for tx, _ in wanted}
    for r in _list(view["receipts"], 96):
        tx = _hex(r["transactionHash"], 64)
        h = _number(r["blockNumber"])
        pos = _number(r["transactionIndex"])
        _check(tx not in seen and (h, pos) not in slots and type(r["status"]) is str
               and r["status"] == "0x1")
        seen.add(tx)
        slots.add((h, pos))
        digest, ts, positions = blocks[h]
        _check(digest == _hex(r["blockHash"], 64))
        # Standard eth_getBlockByNumber(..., false), or a position retained
        # by the caller from that trusted response when discarding other txs.
        _check(positions[str(pos)] == tx)
        previous = None
        for log in _list(r["logs"], 4096):
            ix = _number(log["logIndex"])
            _check((previous is None or ix == previous + 1) and (h, ix) not in sequence)
            previous = ix
            sequence[h, ix] = (pos, tx, _payload(log))
            _check(log["removed"] is False and _hex(log["transactionHash"], 64) == tx
                   and _number(log["transactionIndex"]) == pos and _number(log["blockNumber"]) == h
                   and _hex(log["blockHash"], 64) == digest)
            if "blockTimestamp" in log:
                _check(_number(log["blockTimestamp"]) == ts)
            if (tx, ix) not in wanted:
                continue
            topics = _list(log["topics"], 3)
            _check(_hex(log["address"], 40) == USDC and len(topics) == 3
                   and _hex(topics[0], 64) == TRANSFER)
            parties = _address(topics[1]), _address(topics[2])
            _check(parties[0] != parties[1])
            events[tx, ix] = ((h, pos, ix), digest, ts, parties, int(_hex(log["data"], 64), 16))
    _check(set(events) == wanted)
    # Global log order and transaction order must agree in each block.
    by_log = [(h, sequence[h, ix][0]) for h, ix in sorted(sequence)]
    _check(by_log == sorted(by_log))
    return events, {k: v for k, v in sequence.items() if v[1] in required}


def _compare(orders, notices, left, right, links):
    payments, purposes, used, refunds = {}, defaultdict(set), {}, {}
    wallet = None
    for row in _list(orders, 32):
        _keys(row, "order tx log payer payee amount_atomic")
        n = _order(row)
        key = _ref(row["tx"], row["log"])
        payer, payee = _hex(row["payer"], 40), _hex(row["payee"], 40)
        _check(wallet in (None, payer) and payer != payee)
        wallet = payer
        payment = key, payer, payee, _amount(row["amount_atomic"])
        _check(payments.setdefault(n, payment) == payment)
        _check(used.setdefault(key, ("payment", n)) == ("payment", n))
    _check(payments and left is not right)
    for row in _list(notices, 128):
        n = _order(row)
        k = row["kind"]
        _check(n in payments and type(k) is str and k in NOTICES)
        purposes[n].add(k)
        if k != "wallet_transfer":
            _keys(row, "order kind")
            continue
        _keys(row, "order kind tx log amount_atomic")
        key = _ref(row["tx"], row["log"])
        data = n, _amount(row["amount_atomic"])
        _check(refunds.setdefault(key, data) == data)
        _check(used.setdefault(key, ("refund", n)) == ("refund", n))
    _check(len(refunds) <= 64)
    linked = set()
    for link in _list(links, 128):
        _keys(link, "order payment_tx payment_log return_tx return_log amount_atomic")
        n = _order(link)
        _check(payments[n][0] == _ref(link["payment_tx"], link["payment_log"]))
        key = _ref(link["return_tx"], link["return_log"])
        _check(refunds[key] == (n, _amount(link["amount_atomic"])))
        linked.add(key)

    wanted = set(used)
    evidence, sequence = _events(left, wanted)
    _check((evidence, sequence) == _events(right, wanted))
    low, high = sorted((_header(left["final"]), _header(right["final"])))
    _check(low == high or (low[0] < high[0] and low[1] != high[1] and low[2] < high[2]))
    accounted = defaultdict(int)
    unlinked = defaultdict(int)
    for key, (n, amount) in refunds.items():
        original, payer, payee, _ = payments[n]
        event = evidence[key]
        _check(evidence[original][0] < event[0] and original[0] != key[0]
               and event[3:] == ((payee, payer), amount))
        if key in linked:
            accounted[n] += amount
        else:
            unlinked[n] += 1

    results = []
    for n, (key, payer, payee, debit) in sorted(payments.items()):
        _check(evidence[key][3:] == ((payer, payee), debit) and accounted[n] <= debit)
        basis = ("full" if accounted[n] == debit else
                 "partial" if accounted[n] else "none")
        results.append({"order": n, "paid_atomic": str(debit), "notice_types": sorted(purposes[n]),
                        "linked_return_atomic": str(accounted[n]), "coverage": basis,
                        "unlinked_events": unlinked[n],
                        "not_offset_in_batch_atomic": str(debit - accounted[n])})
    return {"chain": "eip155:8453", "asset": USDC, "decimals": 6, "orders": results,
            "linked_event_count": len(linked), "wallet_balance_known": False,
            "restores_budget": False, "authorizes_payment": False,
            "authorizes_retry": False, "closes_order": False}


def compare(orders, notices, left, right, *, authenticated_links=None):
    """Compare one snapshot. Pass only separately authenticated links by keyword.

    No network, signatures, approvals or persistence. Caller authenticates both
    providers, finalized block membership and the mapping from charge to order.
    A link must bind the order, charge, return and amount. Never supply links
    inferred from timing or copied from an unauthenticated notice. Without
    links, even matching reverse transfers stay unallocated. On ValueError,
    discard the whole comparison and hold. See docs/REFUNDS.md.
    """
    try:
        return _compare(orders, notices, left, right,
                        [] if authenticated_links is None else authenticated_links)
    except (ValueError, TypeError, KeyError, AttributeError, IndexError, OverflowError):
        raise ValueError("invalid or conflicting refund evidence") from None
