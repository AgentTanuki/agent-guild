"""Compare a local payout export with independently checked receipt positions.

Python 3.10+ standard library. No network access, signing, retries or payment.
Use one trusted chain and asset snapshot per invocation. Only local labels and
integer amounts, with one order per transfer. Never execute CSV contents.
"""
import csv
import io
import re


class _Hold(Exception):
    pass


_FIELDS = ["order", "tx", "index_kind", "i", "status", "atomic"]
_CAP = 2**256 - 1
_FORBIDDEN = dict(authorizes_payment=False, authorizes_refund=False, authorizes_replay=False)


def _need(condition, reason):
    if not condition:
        raise _Hold(reason)


def _label(value):
    _need(type(value) is str and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}", value), "label")
    return value


def _amount(value):
    _need(type(value) is int and 0 < value <= _CAP, "amount")
    return value


def _quantity(text, limit, reason):
    _need(re.fullmatch(r"(?:0|[1-9][0-9]{0,77})", text), reason)
    x = int(text)
    _need(x <= limit, reason)
    return x


def _fields(obj, keys):
    _need(type(obj) is dict and obj.keys() == set(keys.split()), "shape")


def _catalogue(snapshot):
    _fields(snapshot, "chain asset unit due receipts")
    for k in ("chain", "asset", "unit"):
        _label(snapshot[k])
    due, receipts = snapshot["due"], snapshot["receipts"]
    _need(type(due) is dict and 0 < len(due) <= 512 and
          type(receipts) is list and 0 < len(receipts) <= 512, "scope")
    for key, total in due.items():
        _label(key)
        _amount(total)

    # An ordinal must be resolved against the complete receipt, including
    # unrelated events. A block log index belongs to one transaction only.
    mapped, occupied, required = {}, set(), {}
    total = 0
    for row in receipts:
        _fields(row, "chain asset unit tx block final complete success logs")
        _need(all(_label(row[k]) == snapshot[k] for k in ("chain", "asset", "unit")), "scope")
        _need(all(row[k] is True for k in ("final", "complete", "success")), "receipt_unverified")
        tx, block, logs = _label(row["tx"]), _label(row["block"]), row["logs"]
        _need(tx not in mapped, "duplicate_receipt")
        _need(type(logs) is list and len(logs) > 0, "empty_receipt")
        total += len(logs)
        _need(total <= 8192, "receipt_limit")
        previous = None
        for log in logs:
            _need(type(log) is dict, "log")
            key = log.get("block_index")
            _need(type(key) is int and 0 <= key <= 2**53-1 and
                  (previous is None or key == previous+1), "index_order")
            previous = key
            _need((block, key) not in occupied, "position_collision")
            occupied.add((block, key))
            if log.get("unrelated") is True:
                _fields(log, "block_index unrelated")
                continue
            _fields(log, "block_index order atomic")
            ref = _label(log["order"])
            _need(ref in due, "unknown_order")
            required[(tx, key)] = (ref, _amount(log["atomic"]))
        mapped[tx] = (logs[0]["block_index"], len(logs))
    _need(set(ref for ref, _ in required.values()) == set(due), "order_without_evidence")
    return mapped, required


def _compare(snapshot, text):
    _need(type(text) is str and 0 < len(text) <= 1_000_000 and "\x00" not in text
          and not re.search(r"\r(?!\n)", text), "csv")
    mapped, expected = _catalogue(snapshot)
    reader = csv.reader(io.StringIO(text, newline=""), strict=True)
    _need(next(reader, None) == _FIELDS, "header")
    paid = dict.fromkeys(snapshot["due"], 0)
    observed = set()
    count = 0
    for row in reader:
        count += 1
        _need(count <= 8192 and len(row) == len(_FIELDS), "row")
        ref, tx, kind, raw, state, value = row
        _need(_label(ref) in paid and _label(tx) in mapped, "binding")
        _need(state == "ok", "status")
        first, n = mapped[tx]
        i = _quantity(raw, 2**53-1, "index")
        if kind == "receipt":
            _need(i < n, "ordinal_range")
            idx = first+i
        else:
            _need(kind == "block", "unknown_index_kind")
            idx = i
        key = (tx, idx)
        amount = _quantity(value, _CAP, "amount")
        _need(key in expected and expected[key] == (ref, amount), "event_mismatch")
        if key not in observed:
            paid[ref] += amount
            _need(paid[ref] <= _CAP, "amount")
            observed.add(key)
    _need(observed == expected.keys(), "incomplete_export")
    return dict(state="compared", rows=count, events=len(observed), repeats=count-len(observed),
                orders=[dict(ref=ref, due=due, observed=paid[ref], gap=paid[ref]-due)
                        for ref, due in sorted(snapshot["due"].items())], **_FORBIDDEN)


def compare(snapshot, text):
    """Return observations or a batch hold. Never infer a missing transfer.

    The caller vouches for the exact chain, asset, atomic unit, receipt
    completeness, finality, successful execution and transfer-to-order binding.
    The block label must identify the exact block hash within this snapshot.
    The text belongs to this same single-chain, single-asset export. Translate
    source labels consistently before calling, retaining distinct IDs.
    """
    try:
        return _compare(snapshot, text)
    except _Hold as exc:
        return dict(state="hold", reason=str(exc), **_FORBIDDEN)
    except csv.Error:
        return dict(state="hold", reason="csv", **_FORBIDDEN)
