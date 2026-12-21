"""Compare a partial page of positive integer shares with independently known transfers.

All identifiers are private, snapshot-local positive integer aliases. No network,
payment, signed message, or automatic action. See README.md for preconditions.
"""
from collections import defaultdict
import json
import re
import sys

SCHEMA = "agent-guild/payout-window/1"
MAX_ROWS = 4096
MAX_BYTES = 1048576
AMOUNT = re.compile("[1-9][0-9]{0,35}")


def need(test):
    if not test:
        raise ValueError("unsupported statement")


def positive_alias(value):
    need(type(value) is int and 1 <= value <= 2**53 - 1)
    return value


def amount(text):
    need(type(text) is str and AMOUNT.fullmatch(text))
    return int(text)


def without_duplicates(pairs):
    result = dict(pairs)
    need(len(result) == len(pairs))
    return result


def parse(raw):
    need(type(raw) is bytes and 0 < len(raw) <= MAX_BYTES)
    return json.loads(raw.decode("utf-8"), object_pairs_hook=without_duplicates)


def compare(doc):
    need(type(doc) is dict and set(doc) == {"schema", "total_rows", "roster", "events", "shares"})
    need(doc["schema"] == SCHEMA and doc["roster"] in ("observed", "complete"))
    events, shares, total = doc["events"], doc["shares"], doc["total_rows"]
    need(type(events) is list and 1 <= len(events) <= MAX_ROWS)
    need(type(shares) is list and len(shares) <= MAX_ROWS)
    need(total is None or (type(total) is int and 0 <= total <= 2**53 - 1))
    amounts, pieces, used = {}, defaultdict(int), set()
    for event in events:
        need(type(event) is list and len(event) == 2)
        key = positive_alias(event[0])
        need(key not in amounts)
        amounts[key] = amount(event[1])
    for row in shares:
        need(type(row) is list and len(row) == 3)
        key, part = map(positive_alias, row[:2])
        need(key in amounts and (key, part) not in used)
        used.add((key, part))
        pieces[key] += amount(row[2])

    known = doc["roster"] == "complete"
    left = None if total is None else total - len(shares)
    minimum = capacity = 0
    rows = []
    reasons = []
    if left is not None and left < 0:
        reasons.append("visible_exceeds_declared_count")
    for key in sorted(amounts):
        delta = amounts[key] - pieces[key]
        state = "amount_balances"
        if delta < 0:
            state = "visible_above_event"
        if delta > 0:
            state = "visible_below_event"
            minimum += 1
            capacity += delta
        rows.append(dict(event=key, visible=str(pieces[key]), difference=str(delta), state=state))
    if any(r["state"] == "visible_above_event" for r in rows):
        reasons.append("visible_above_event")
    if left is not None and left >= 0:
        if left < minimum:
            reasons.append("too_few_unseen_rows")
        if known and left > capacity:
            reasons.append("too_many_unseen_rows")

    if reasons:
        status = "cannot_balance_as_stated"
    elif left is None:
        status = "row_count_unknown"
    elif left:
        status = "incomplete_view"
    else:
        status = "visible_amounts_balance"
    return dict(schema=SCHEMA, finding=status, roster=doc["roster"], reasons=reasons,
                visible_rows=len(shares), unseen_rows=left if left is None or left >= 0 else None,
                events_below_amount=minimum, units_left_in_underfilled_events=str(capacity),
                events=rows, action="hold", authorized_actions=[])


def main():
    try:
        need(len(sys.argv) == 1)
        result = compare(parse(sys.stdin.buffer.read(MAX_BYTES + 1)))
    except (ValueError, UnicodeError, TypeError, RecursionError):
        print(json.dumps(dict(schema=SCHEMA, finding="invalid_input", action="hold",
                              authorized_actions=[]), separators=(",", ":"), sort_keys=True))
        return 2
    print(json.dumps(result, separators=(",", ":"), sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
