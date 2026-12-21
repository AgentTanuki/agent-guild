"""Local, one-to-one ledger comparison. No I/O except the CLI's standard streams."""
import json
import re
import sys
from collections import defaultdict
from datetime import datetime
from math import factorial, perm

SCHEMA = "agent-guild/ledger-pairs/v1"
KEY = re.compile(r"[a-z][a-z0-9_-]{0,31}")
TIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{6}Z")
MAX_BYTES = 65536
MAX_ROWS = 128


def need(ok):
    if not ok:
        raise ValueError("invalid observation")


def unique(pairs):
    d = {}
    for k, v in pairs:
        need(k not in d)
        d[k] = v
    return d


def token(value):
    return type(value) is str and KEY.fullmatch(value) is not None


def check_rows(rows):
    need(type(rows) is list and 0 < len(rows) <= MAX_ROWS)
    for r in rows:
        need(type(r) is dict and set(r) == {"owner", "peer", "delta", "at", "event"})
        need(token(r["owner"]) and token(r["peer"]) and r["owner"] != r["peer"])
        need(type(r["delta"]) is int and 0 < abs(r["delta"]) < 2**53)
        need(r["event"] is None or token(r["event"]))
        need(type(r["at"]) is str and TIME.fullmatch(r["at"]))
        datetime.strptime(r["at"], "%Y-%m-%dT%H:%M:%S.%fZ")


def locate(saved, current):
    # Each account's exact recording time is a locator only within this book.
    def index(rows):
        records = defaultdict(list)
        for r in rows:
            records[(r["owner"], r["at"])].append(r)
        return records

    old, new = index(saved), index(current)
    counts = dict(same=0, newly_tagged=0, changed=0, missing=0, collisions=0)
    for key in old.keys() | new.keys():
        a, b = old[key], new[key]
        if len(a) > 1 or len(b) > 1:
            counts["collisions"] += 1
        elif not a:
            continue
        elif not b:
            counts["missing"] += 1
        elif a == b:
            counts["same"] += 1
        elif a[0]["event"] is None and dict(a[0], event=b[0]["event"]) == b[0]:
            counts["newly_tagged"] += 1
        else:
            counts["changed"] += 1
    return counts


def ways(n, debits_named, credits_named):
    # Opposite-side occurrences of the same reference are already reserved.
    if debits_named + credits_named > n:
        return 0
    return perm(n - credits_named, debits_named) * factorial(n - debits_named)


def assignments(rows):
    groups = defaultdict(lambda: [[], []])
    tagged = [{}, {}]
    for i, r in enumerate(rows):
        x, y, units, event = r["owner"], r["peer"], r["delta"], r["event"]
        side = int(units > 0)
        key = (x, y, -units) if not side else (y, x, units)
        groups[key][side].append(i)
        if event is not None:
            if event in tagged[side]:
                return "repeated_reference", None, []
            tagged[side][event] = key, i

    result = {}
    shared = tagged[0].keys() & tagged[1].keys()
    for e in shared:
        key, i = tagged[0][e]
        other, j = tagged[1][e]
        if key != other:
            return "conflicting_reference", None, []
        result[i] = ("same_reference", [j])

    total = 1
    for left, right in groups.values():
        a = [i for i in left if rows[i]["event"] not in shared]
        b = [j for j in right if rows[j]["event"] not in shared]
        n = len(a)
        u = sum(rows[i]["event"] is not None for i in a)
        v = sum(rows[j]["event"] is not None for j in b)
        if n != len(b) or u + v > n:
            return "no_complete_pairing", 0, []
        total *= ways(n, u, v)
        for i in a:
            allowed = []
            has_i = int(rows[i]["event"] is not None)
            for j in b:
                has_j = int(rows[j]["event"] is not None)
                if not (has_i and has_j) and ways(n - 1, u - has_i, v - has_j):
                    allowed.append(j)
            need(allowed)
            basis = "forced_by_model" if len(allowed) == 1 else "ambiguous"
            result[i] = (basis, allowed)
    pairs = [dict(debit=i, credits=result[i][1], basis=result[i][0]) for i in sorted(result)]
    return "multiple_pairings" if total > 1 else "one_pairing", total, pairs


def compare(doc):
    need(type(doc) is dict and set(doc) == {"schema", "ledger", "asset", "coverage", "saved", "current"})
    need(doc["schema"] == SCHEMA and token(doc["ledger"]) and token(doc["asset"]))
    need(doc["coverage"] in ("complete", "partial"))
    old, new = doc["saved"], doc["current"]
    check_rows(old)
    check_rows(new)
    located = locate(old, new)
    count, pairs = None, []
    if located["collisions"] or located["missing"] or located["changed"]:
        reason = "check_row_history"
    elif doc["coverage"] != "complete":
        reason = "need_complete_scope"
    else:
        reason, count, pairs = assignments(new)
    return outcome(reason, located, count, pairs)


def outcome(reason, located=None, count=None, pairs=None):
    return dict(schema=SCHEMA, decision="hold", reason=reason, locators=located,
                assignment_count=None if count is None else str(count), pairs=pairs or [],
                independent_link_verified=False, order_verified=False, fee_atomic="0",
                authorized_actions=[])


def inspect(raw):
    try:
        need(type(raw) is bytes and 0 < len(raw) <= MAX_BYTES)
        return compare(json.loads(raw.decode("utf-8"), object_pairs_hook=unique))
    except (ValueError, TypeError, OverflowError, RecursionError):
        return outcome("invalid_input")


if __name__ == "__main__":
    print(json.dumps(inspect(sys.stdin.buffer.read(MAX_BYTES + 1)), separators=(",", ":")))
