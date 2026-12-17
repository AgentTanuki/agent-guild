"""Compare a BaseOnchain report locally. Keep the cost of a lookup separate.

Python 3.10+, standard library. No payment, network, uploads or wallet code.
See verifiers/lookup-recovery/README.md for caller responsibilities.
"""
import json
import re

CHAIN = "eip155:8453"
TOKEN = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"
TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
_LIMIT = 2**53 - 1


class Hold(ValueError):
    """Keep the original records. Do not infer success or permission to retry."""


def _require(condition, reason="unsupported or inconsistent evidence"):
    if not condition:
        raise Hold(reason)


def _fields(x, names):
    _require(type(x) is dict and x.keys() == set(names.split()), "unexpected fields")


def _object(pairs):
    obj = dict(pairs)
    _require(len(obj) == len(pairs), "duplicate field")
    return obj


def _unexpected(_):
    raise Hold("invalid number")


def _parse(raw):
    _require(type(raw) is bytes and 0 < len(raw) <= 2_000_000, "expected bounded JSON bytes")
    try:
        result = json.loads(raw.decode("utf-8"), object_pairs_hook=_object, parse_constant=_unexpected)
    except (ValueError, RecursionError, OverflowError):
        raise Hold("unreadable JSON") from None
    _require(type(result) is dict, "expected object")
    return result


def _number(x):
    _require(type(x) is int and 0 <= x <= _LIMIT)
    return x


def _quantity(s):
    _require(type(s) is str and re.fullmatch("0x(0|[1-9a-f][0-9a-f]{0,13})", s))
    return _number(int(s, 16))


def _hex(x, digits=64, prefix="0x"):
    _require(type(x) is str and len(x) == len(prefix) + digits and x.startswith(prefix)
             and re.fullmatch("[0-9a-f]+", x[len(prefix):]))
    return x


def _id(x, prefix=""):
    v = _hex(x, prefix=prefix)
    _require(int(v[len(prefix):], 16) > 0)
    return v


def _address(word):
    _require(_hex(word)[2:26] == "0"*24)
    return "0x" + word[-40:]


def _amount(text, units):
    _require(type(text) is str and re.fullmatch(r"(?:0|[1-9][0-9]{0,77})(?:\.[0-9]{1,6})?", text))
    whole, _, fraction = text.partition(".")
    _require(int(whole) * 1_000_000 + int(fraction.ljust(6, "0")) == units, "display amount differs")


def _log_fields(row, log):
    _require(type(row) is dict and type(log) is dict and log.get("removed") is False)
    index = _quantity(log.get("logIndex"))
    _require(index == _number(row.get("log_index")), "block log position differs")
    token = _hex(log.get("address"), 40)
    topics = log.get("topics")
    data = log.get("data")
    _require(type(topics) is list and len(topics) <= 4 and all(_hex(t) for t in topics))
    _require(type(data) is str and len(data) % 2 == 0 and re.fullmatch("0x[0-9a-f]*", data))
    _require(row.get("event") in ("erc20_transfer", "unknown"))
    _require(row.get("token") == token and row.get("topics") == topics and row.get("data") == data,
             "report differs from receipt")
    if token != TOKEN or not topics or topics[0] != TRANSFER:
        return index, None
    _require(len(topics) == 3 and row.get("event") == "erc20_transfer")
    raw = int(_hex(data), 16)
    _require(_address(topics[1]) == row.get("from") and _address(topics[2]) == row.get("to")
             and str(raw) == row.get("amount_raw") and row.get("symbol") == "USDC"
             and _number(row.get("decimals")) == 6, "decoded transfer differs")
    _amount(row.get("amount"), raw)
    return index, raw


def compare_report(export, receipt, *, target, block_hash, chain, finalized):
    """Check the raw log sequence against a separate, caller-verified Base receipt.

    Supply exact JSON bytes. Pin target and canonical block outside both inputs.
    Only the USDC Transfer subset is interpreted. No order allocation is inferred.
    """
    _require(chain == CHAIN and finalized is True, "verify the independent source first")
    _id(target, "0x")
    _id(block_hash, "0x")
    a, b = _parse(export), _parse(receipt)
    _require(a.get("service") == "base-onchain" and a.get("kind") == "transaction"
             and a.get("found") is True and a.get("chain_id") == CHAIN and a.get("chain") == "base"
             and a.get("status") == "success" and a.get("logs_truncated") is False)
    _require(a.get("tx_hash") == b.get("transactionHash") == target and b.get("blockHash") == block_hash
             and b.get("status") == "0x1" and _number(a.get("block_number")) == _quantity(b.get("blockNumber")))
    position = _quantity(b.get("transactionIndex"))
    for field in ("from", "to"):
        _require(a.get(field) == _hex(b.get(field), 40))
    rows, logs = a.get("logs"), b.get("logs")
    _require(type(rows) is list and type(logs) is list and
             len(rows) == _number(a.get("logs_count")) == len(logs) <= 500)
    transfers, previous = [], None
    for row, log in zip(rows, logs):
        n, amount = _log_fields(row, log)
        _require(log.get("transactionHash") == target and log.get("blockHash") == block_hash
                 and log.get("blockNumber") == b["blockNumber"]
                 and _quantity(log.get("transactionIndex")) == position)
        _require(previous is None or n == previous + 1, "nonconsecutive receipt positions")
        previous = n
        if amount is not None:
            transfers.append({"index": n, "atomic": str(amount)})
    total = sum(int(t["atomic"]) for t in transfers)
    summary = a.get("transfer_summary")
    _require(type(summary) is dict)
    totals = summary.get("by_token")
    _require(type(totals) is list and len(totals) <= len(logs)
             and all(type(t) is dict and _hex(t.get("token"), 40) for t in totals))
    usdc = [t for t in totals if t["token"] == TOKEN]
    _require(len(usdc) == int(bool(transfers)), "missing or extra native USDC total")
    if transfers:
        t = usdc[0]
        _require(_number(t.get("transfer_count")) == len(transfers) and t.get("total_raw") == str(total)
                 and t.get("symbol") == "USDC" and _number(t.get("decimals")) == 6)
        _amount(t.get("total_amount"), total)
    return {"compared_logs": len(logs), "unassigned_usdc": transfers,
            "gross_event_units": str(total),
            "orders_assigned": 0, "authorized_actions": []}


def recovery_request(observations):
    """Return only small references for an optional guild_x402_reconcile request.

    One row per actual attempt, never per quote or per event in the report.
    Local digests supplied by the buyer name orders, exact terms, authorizations
    and the quoted input. Only a separately verified charge gets a transfer ID.
    """
    _require(type(observations) is list and 1 <= len(observations) <= 32, "expected 1 to 32 attempts")
    numbers = {k: {} for k in ("purchase", "terms", "authorization", "transfer")}
    attempts = []
    targets, charges = {}, {}
    for row in observations:
        _fields(row, "order terms authorization input_hash target charge settlement delivered")
        order, terms, auth, query = (_id(row[k]) for k in ("order", "terms", "authorization", "input_hash"))
        target = _id(row["target"], "0x")
        _require(targets.setdefault(query, target) == target, "input hash linked to two targets")
        state = row["settlement"]
        _require(state in ("unknown", "pending", "confirmed", "consumed", "unused_after_expiry")
                 and type(row["delivered"]) is bool)
        refs = dict(purchase=order, terms=(terms, query, target), authorization=auth)
        charge = row["charge"]
        _require((charge is not None) == (state == "confirmed"), "settlement evidence incomplete")
        if charge is not None:
            _fields(charge, "chain asset tx log_index verified")
            _require(charge["chain"] == CHAIN and charge["asset"] == TOKEN and charge["verified"] is True)
            tx = _id(charge["tx"], "0x")
            _require(tx != target, "the transaction being looked up cannot pay for its own lookup")
            key = (tx, _number(charge["log_index"]))
            _require(charges.setdefault(key, query) == query, "one paid event attributed to different inputs")
            refs["transfer"] = key
        draft = {name: numbers[name].setdefault(value, len(numbers[name])+1) for name, value in refs.items()}
        attempts.append(dict(draft, settlement=state, delivered=row["delivered"]))
    return {"attempts": attempts}
