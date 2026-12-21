"""Count returning payer keys on one operation. Offline, ordinary Python 3.10+.

The caller checks event finality, identifiers, labels, dates and coverage.
No account, network, disk, payment or signing code. Keep this input local.
"""
import json
import re
import sys
from collections import Counter, defaultdict
from datetime import date, timedelta

SCHEMA = "agent-guild/returning-payers/v1"
MAX_BYTES = 2_000_000
MAX_ROWS = 8192
_FIELDS = {"scope", "event", "day", "payer", "operation", "evidence"}
_HEADER = {"schema", "scope", "operation", "until", "days", "coverage", "unresolved", "rows"}
_POLICIES = {
    "exclude_receipted_tests_and_self": {"unlabelled", "sender_match"},
    "also_exclude_sender_matches": {"unlabelled"},
}
_LABELS = {"first_party", "test_receipt", "sender_match", "unlabelled"}
_ID = re.compile(r"[a-z0-9][a-z0-9_.:-]{0,127}")


def _need(cond):
    if not cond:
        raise ValueError("invalid or inconsistent input")


def _label(value):
    _need(type(value) is str and _ID.fullmatch(value))
    return value


def _day(value):
    _need(type(value) is str and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value))
    return date.fromisoformat(value)


def _unique_object(items):
    result = dict(items)
    _need(len(result) == len(items))
    return result


def _read(packet):
    _need(type(packet) is dict and set(packet) == _HEADER and packet["schema"] == SCHEMA)
    _need(type(packet["days"]) is int and 1 <= packet["days"] <= 366)
    _need(type(packet["unresolved"]) is int and 0 <= packet["unresolved"] <= 10**9)
    _need(packet["coverage"] in ("complete", "sample"))
    end = _day(packet["until"])
    width = timedelta(days=packet["days"])
    split = end - width
    start = split - width
    scope = _label(packet["scope"])
    _label(packet["operation"])
    rows = packet["rows"]
    _need(type(rows) is list and len(rows) <= MAX_ROWS)
    seen = {}
    for row in rows:
        _need(type(row) is dict and set(row) == _FIELDS)
        _need(row["scope"] == scope and _label(row["evidence"]) in _LABELS)
        key = _label(row["event"])
        value = (_day(row["day"]), _label(row["payer"]), _label(row["operation"]), row["evidence"])
        _need(start <= value[0] < end and seen.setdefault(key, value) == value)
    return start, split, end, seen


def _group(index):
    counts = Counter(payer for _, payer in index)
    daily = defaultdict(set)
    for day, payer in index:
        daily[payer].add(day)
    return {
        "events": len(index),
        "distinct_payers": len(counts),
        "one_event": sum(n == 1 for n in counts.values()),
        "multiple_events": sum(n >= 2 for n in counts.values()),
        "multiple_utc_days": sum(len(days) >= 2 for days in daily.values()),
    }


def _measure(accepted, split, complete):
    before = [(day, payer) for day, payer in accepted if day < split]
    after = [(day, payer) for day, payer in accepted if day >= split]
    old = {payer for _, payer in before}
    new = {payer for _, payer in after}
    recent = _group(after)
    observed = recent["multiple_utc_days"] >= 2
    return {
        "previous": _group(before),
        "current": recent,
        "seen_in_both": len(old & new),
        "seen_only_in_current": len(new - old),
        "seen_only_in_previous": len(old - new),
        "two_payers_each_on_two_current_dates": (
            "observed" if observed else "below_threshold" if complete else "unknown"
        ),
    }


def compare(packet):
    """Compare two adjacent windows. Keys in the output never come from the rows."""
    start, split, end, seen = _read(packet)
    target = [row for row in seen.values() if row[2] == packet["operation"]]
    complete = packet["coverage"] == "complete" and packet["unresolved"] == 0
    result = {
        "schema": SCHEMA,
        "previous_from_utc": start.isoformat(),
        "current_from_utc": split.isoformat(),
        "until_utc_exclusive": end.isoformat(),
        "coverage": packet["coverage"],
        "unresolved": packet["unresolved"],
        "complete_as_declared": complete,
        "copies_ignored": len(packet["rows"]) - len(seen),
        "other_operations": len(seen) - len(target),
        "target_by_evidence": dict(sorted(Counter(v[3] for v in target).items())),
        "first_ever_payers": None,
        "independent_customers": None,
        "authorizes_spend": False,
    }
    for name, labels in _POLICIES.items():
        accepted = [(d, p) for d, p, _, kind in target if kind in labels]
        result[name] = _measure(accepted, split, complete)
    return result


def changes(left, right):
    """Compare two local classifications of exactly the same inventory.

    A changed set of one-event payers can leave all the published counts unchanged.
    Counts below refer to the current window of the requested operation only.
    """
    a, b = compare(left), compare(right)
    _need(all(left[k] == right[k] for k in _HEADER - {"rows"}))
    _, split, _, first = _read(left)
    _, _, _, second = _read(right)
    _need(first.keys() == second.keys() and all(first[k][:3] == second[k][:3] for k in first))

    def singles(items, allowed):
        c = Counter(p for d, p, op, role in items.values()
                    if d >= split and op == left["operation"] and role in allowed)
        return {p for p, n in c.items() if n == 1}

    out = {}
    for name, allowed in _POLICIES.items():
        old, new = singles(first, allowed), singles(second, allowed)
        out[name] = {"same_counts": a[name]["current"] == b[name]["current"],
                     "one_event_overlap": len(old & new),
                     "one_event_removed": len(old - new),
                     "one_event_added": len(new - old)}
    return out


def main():
    try:
        raw = sys.stdin.buffer.read(MAX_BYTES + 1)
        _need(len(raw) <= MAX_BYTES)
        payload = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
        result = compare(payload)
    except (ValueError, OverflowError, TypeError, RecursionError):
        print('{"error":"invalid_or_conflicting_input","authorizes_spend":false}')
        return 2
    print(json.dumps(result, sort_keys=True, separators=(",", ":"), allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
