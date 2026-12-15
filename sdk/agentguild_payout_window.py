"""Local comparison of a worker's award register and settlement export.

One chain and asset. All inputs come from the caller's trusted verifier.
Times are UTC Unix seconds, amounts are atomic integers encoded as strings.
Use compare_json for raw bytes or compare for checked, decoded JSON values.
No signing, payment or network access. Python 3.10+.
"""
import json
import re

_NO = dict(authorizes_payment=False, authorizes_replay=False, authorizes_refund=False)
_MAX = 2**53 - 1
_KEY = re.compile("[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}")


class _Hold(Exception):
    pass


def _need(condition, reason):
    if not condition:
        raise _Hold(reason)


def _record(value, fields):
    _need(type(value) is dict and value.keys() == set(fields.split()), "shape")


def _label(value):
    _need(type(value) is str and _KEY.fullmatch(value), "label")
    return value


def _number(value):
    _need(type(value) is int and 0 <= value <= _MAX, "coordinate")
    return value


def _list(value, cap=512, minimum=0):
    _need(type(value) is list and minimum <= len(value) <= cap, "size")
    return value


def _terms(row):
    left = _label(row["sender"])
    right = _label(row["recipient"])
    raw = row["atomic"]
    _need(left != right and type(raw) is str and re.fullmatch("[1-9][0-9]{0,77}", raw)
          and int(raw) < 2**256, "terms")
    return left, right, int(raw)


def _records(stream, scope, now):
    receipts, events, heights, hashes, occupied = {}, {}, {}, {}, set()
    count = 0
    for r in _list(stream):
        _record(r, "chain asset tx block height at final complete success logs")
        _need((_label(r["chain"]), _label(r["asset"])) == scope, "scope")
        _need(r["final"] is True and r["success"] is True and r["complete"] is True, "receipt")
        tx, block, h = _label(r["tx"]), _label(r["block"]), _number(r["height"])
        stamp = _number(r["at"])
        _need(tx not in receipts and stamp <= now, "duplicate_or_future")
        _need(heights.setdefault(h, (block, stamp)) == (block, stamp) and
              hashes.setdefault(block, h) == h, "fork_or_time")
        logs = _list(r["logs"], 8192, 1)
        count += len(logs)
        _need(count <= 8192, "log_limit")
        first = None
        for pos, log in enumerate(logs):
            _need(type(log) is dict and "index" in log, "log")
            idx = _number(log["index"])
            if first is None:
                first = idx
            _need(first + pos == idx and (block, idx) not in occupied, "log_index")
            occupied.add((block, idx))
            if log.get("unrelated") is True:
                _record(log, "index unrelated")
                continue
            _record(log, "index sender recipient atomic")
            events[tx, idx] = stamp, _terms(log)
        receipts[tx] = (first, len(logs), block)
    stamps = [heights[h][1] for h in sorted(heights)]
    _need(stamps == sorted(stamps), "block_order")
    return receipts, events


def _compare(data):
    _record(data, "chain asset start end as_of awards receipts observations bindings")
    scope = _label(data["chain"]), _label(data["asset"])
    lo, hi, now = map(_number, (data["start"], data["end"], data["as_of"]))
    _need(lo < hi <= now, "window")
    awards = {}
    for item in _list(data["awards"]):
        _record(item, "award at sender recipient atomic verified")
        key, t = _label(item["award"]), _number(item["at"])
        _need(item["verified"] is True and t <= now and key not in awards, "award")
        awards[key] = t, _terms(item)
    receipts, events = _records(data["receipts"], scope, now)
    seen = set()
    observed = _list(data["observations"], 8192)
    for report in observed:
        _record(report, "tx kind i sender recipient atomic")
        tx, i = _label(report["tx"]), _number(report["i"])
        _need(tx in receipts and report["kind"] in ("receipt", "block"), "coordinate_source")
        first, length, _ = receipts[tx]
        if report["kind"] == "receipt":
            _need(i < length, "ordinal")
            i += first
        coord = tx, i
        _need(coord in events and events[coord][1] == _terms(report), "event_mismatch")
        seen.add(coord)
    _need(len(seen) == len(events), "incomplete_export")
    by_award, by_event = {}, {}
    for link in _list(data["bindings"]):
        _record(link, "award tx block index verified")
        key = _label(link["award"])
        coord = _label(link["tx"]), _number(link["index"])
        block = _label(link["block"])
        _need(link["verified"] is True and key in awards and coord in seen, "binding")
        _need(receipts[coord[0]][2] == block, "binding_block")
        t, terms = awards[key]
        stamp, paid = events[coord]
        _need(terms == paid and t <= stamp, "wrong_parties_amount_or_time")
        _need(by_award.setdefault(key, coord) == coord and
              by_event.setdefault(coord, key) == key, "allocation_conflict")

    def money(rows):
        return str(sum(rows))

    current = {k for k, (t, _) in awards.items() if lo <= t < hi}
    incoming = {e for e, (t, _) in events.items() if lo <= t < hi}
    paid_now = {by_event[e] for e in incoming if e in by_event}
    paid_later = {k for k in current if k in by_award and events[by_award[k]][0] >= hi}
    open_here = current - by_award.keys()
    unattributed = incoming - by_event.keys()
    return dict(
        state="compared", start=lo, end=hi, as_of=now,
        observations=len(observed), events=len(seen), repeated=len(observed) - len(seen),
        linked=len(by_award), unlinked_awards=sorted(awards.keys() - by_award.keys()),
        unlinked_events=len(events) - len(by_event),
        awarded=money(awards[k][1][2] for k in current),
        received=money(events[e][1][2] for e in incoming),
        current_awards_received=money(awards[k][1][2] for k in paid_now & current),
        prior_awards_received=money(awards[k][1][2] for k in paid_now - current),
        received_without_link=money(events[e][1][2] for e in unattributed),
        current_awards_received_later=money(awards[k][1][2] for k in paid_later),
        current_awards_without_link=money(awards[k][1][2] for k in open_here),
        **_NO,
    )


def compare(data):
    """Compare one snapshot. Preserve unknown links even when the quantities match."""
    try:
        return _compare(data)
    except _Hold as exc:
        return dict(state="hold", reason=str(exc), **_NO)


_LIMIT = 2_000_000


def compare_json(raw):
    """Accept one UTF-8 JSON snapshot and reject duplicate keys at any depth."""
    def record(pairs):
        fields = dict(pairs)
        if len(fields) != len(pairs):
            raise ValueError("duplicate key")
        return fields

    def integer(text):
        if len(text) > 16 or text.startswith("-"):
            raise ValueError("expected safe natural number")
        return int(text)

    def bad_number(_):
        raise ValueError("expected integer")

    try:
        if type(raw) is not bytes or len(raw) > _LIMIT:
            raise ValueError("size")
        # The allowed labels and amounts contain no brackets. Check the
        # maximum nesting before handing untrusted bytes to the JSON parser.
        depth = 0
        for token in re.finditer(rb"[{}\[\]]", raw):
            depth += 1 if token[0] in (b"{", b"[") else -1
            if not 0 <= depth <= 5:
                raise ValueError("depth")
        if depth:
            raise ValueError("depth")
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=record, parse_int=integer,
                          parse_float=bad_number, parse_constant=bad_number)
    except (ValueError, RecursionError):
        return dict(state="hold", reason="encoding", **_NO)
    return compare(data)


if __name__ == "__main__":
    import sys

    result = compare_json(sys.stdin.buffer.read(_LIMIT + 1))
    print(json.dumps(result, sort_keys=True, separators=(",", ":")))
    raise SystemExit(0 if result["state"] == "compared" else 2)
