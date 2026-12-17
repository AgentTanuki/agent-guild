"""Compare a local payout export with independently checked receipt positions.

Python 3.10+ standard library. No network access, signing, retries or payment.
Use one trusted chain and asset snapshot per invocation. Only local labels and
integer amounts, with one order per transfer. Never execute CSV contents.
"""
import csv
import hashlib
import io
import json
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


def _compare(snapshot, text, *, by_row=None):
    _need(type(text) is str and 0 < len(text) <= 1_000_000 and "\x00" not in text
          and not re.search(r"\r(?!\n)", text), "csv")
    mapped, expected = _catalogue(snapshot)
    reader = csv.reader(io.StringIO(text, newline=""), strict=True)
    columns = _FIELDS if by_row is None else ["row", *_FIELDS]
    _need(next(reader, None) == columns, "header")
    paid = dict.fromkeys(snapshot["due"], 0)
    observed = set()
    count = 0
    for row in reader:
        count += 1
        _need(count <= 8192 and len(row) == len(columns), "row")
        if by_row is not None:
            name = _label(row.pop(0))
            _need(name not in by_row, "duplicate_row")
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
        if by_row is not None:
            _need(key not in observed, "repeated_event")
            by_row[name] = key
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


# A reviewed export needs a bijection. The totals-only API intentionally
# tolerates repeats, so enforce row identity only on this stricter path.
_REVIEW_FLAGS = {**_FORBIDDEN, "carries_approval": False, "authorizes_release": False}
_REVIEW_KEY = "agent-guild/reviewed-payout-row/1"


def _digest(value):
    raw = json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("ascii")).hexdigest()


def _sha(value):
    return type(value) is str and re.fullmatch("[0-9a-f]{64}", value) is not None


def _time(value):
    return type(value) is int and 0 <= value <= 2**53-1


def _links(snapshot, text):
    by_row = {}
    result = _compare(snapshot, text, by_row=by_row)
    _need(all(order["gap"] == 0 for order in result["orders"]), "totals_differ")
    return by_row, hashlib.sha256(text.encode("utf-8")).hexdigest()


def _pin(snapshot, text, review):
    _fields(review, "issuer decision row scope_sha256 not_before expires")
    for key in ("issuer", "decision", "row"):
        _label(review[key])
    _need(_sha(review["scope_sha256"]), "scope_digest")
    _need(_time(review["not_before"]) and _time(review["expires"]) and
          review["not_before"] < review["expires"], "review_window")
    original, raw = _links(snapshot, text)
    target = review["row"]
    _need(target in original, "missing_original_row")
    tx, block_index = original[target]
    receipt = next(v for v in snapshot["receipts"] if v["tx"] == tx)
    ordinal = block_index - receipt["logs"][0]["block_index"]
    block = receipt["block"]
    log = receipt["logs"][ordinal]
    # Bind the subject, scope and source bytes. The full snapshot makes
    # unrelated logs, expected assignments and block ancestry significant.
    subject = dict(row=target, order=log["order"], atomic=str(log["atomic"]),
                   tx=tx, block=block, block_index=block_index, receipt_index=ordinal)
    fields = dict(schema=_REVIEW_KEY, review=dict(review), subject=subject,
                  snapshot_sha256=_digest(snapshot), links_sha256=_digest(original),
                  export_sha256=raw)
    return fields, original, _digest(fields)


def _hold_result(exc):
    return dict(state="hold", reason=str(exc) if isinstance(exc, _Hold) else "csv",
                **_REVIEW_FLAGS)


def review_record(snapshot, text, review):
    """Construct the evidence to bind to the original review. This is not a signature."""
    try:
        fields, _, digest = _pin(snapshot, text, review)
        return dict(state="record", record_sha256=digest, evidence=fields, **_REVIEW_FLAGS)
    except (_Hold, csv.Error) as exc:
        return _hold_result(exc)


def compare_review(snapshot, original_text, current_text, review, *,
                   retained_sha256, as_of, active):
    """Compare two local exports against independently retained review evidence.

    The caller authenticates the issuer, scope and original digest, supplies
    trusted UTC seconds, and verifies the decision is current and unrevoked.
    The subject is the named row under the original decision. Never reassign
    the decision even when the same transfer appears under a different row.
    """
    try:
        _need(_sha(retained_sha256), "missing_record")
        _need(active is True, "inactive_review")
        fields, before, digest = _pin(snapshot, original_text, review)
        _need(digest == retained_sha256, "record_mismatch")
        _need(_time(as_of) and review["not_before"] <= as_of < review["expires"],
              "outside_window")
        after, raw = _links(snapshot, current_text)
        row = review["row"]
        old = before[row]
        new = after.get(row)
        # The coverage and uniqueness checks imply exactly one holder.
        holder = next(name for name, key in after.items() if key == old)
        changed = sum(before.get(k) != after.get(k) for k in before.keys() | after.keys())
        if new is None:
            state = "reviewed_row_missing"
        elif old != new:
            state = "reviewed_row_changed"
        elif changed:
            state = "other_rows_changed"
        elif original_text != current_text:
            state = "encoding_changed"
        else:
            state = "unchanged"
        return dict(state=state, record_sha256=digest, original=fields["subject"],
                    current=None if new is None else dict(tx=new[0], block_index=new[1]),
                    prior_event_now_at=holder, changed_row_ids=changed,
                    current_export_sha256=raw, current_links_sha256=_digest(after),
                    **_REVIEW_FLAGS)
    except (_Hold, csv.Error) as exc:
        return _hold_result(exc)
