"""Compare observations of one-result, one-effect, one-charge orders offline.

No network, credentials, logs, lease, storage, retries or spending authority.
Give each attempt its own ID across this batch. An unknown effect is None.
IDs are private equality labels, never wallet addresses, secrets or payloads.
See docs/EFFECT_RECONCILIATION.md for the precise contract and limitations.
"""
from collections import defaultdict
import json
import sys

SCHEMA = "agent-guild/order-effects/v1"
MAX_ORDERS = 128
MAX_ATTEMPTS = 512
MAX_REPORTS = 2048
MAX_INPUT = 1024 * 1024
REPORT_FIELDS = {"order", "attempt", "terms", "settlement", "transfer", "applied", "effect", "result"}


def _need(assertion):
    if not assertion:
        raise ValueError("invalid order or observation")


def _ref(n):
    return type(n) is int and 1 <= n <= 65535


def _plan(rows):
    _need(type(rows) is list and 1 <= len(rows) <= MAX_ORDERS)
    orders, owners = {}, {}
    for row in rows:
        _need(type(row) is dict and set(row) == {"order", "terms", "attempts"})
        number = row["order"]
        _need(_ref(number) and number not in orders and _ref(row["terms"]))
        attempts = row["attempts"]
        _need(type(attempts) is list and 1 <= len(attempts) <= MAX_ATTEMPTS)
        for a in attempts:
            _need(_ref(a) and a not in owners and len(owners) < MAX_ATTEMPTS)
            owners[a] = number
        orders[number] = row
    return orders, owners


def _report(row):
    _need(type(row) is dict and set(row) == REPORT_FIELDS)
    _need(all(_ref(row[key]) for key in ("order", "attempt", "terms")))
    _need(row["settlement"] in ("confirmed", "no_transfer", "unknown") and
          type(row["settlement"]) is str)
    _need(_ref(row["transfer"]) if row["settlement"] == "confirmed" else row["transfer"] is None)
    _need(row["applied"] is None or type(row["applied"]) is bool)
    _need(_ref(row["effect"]) if row["applied"] is True else row["effect"] is None)
    _need(row["result"] is None or _ref(row["result"]))


def _inspect(planned, actual, reused):
    issues, pending = set(reused), set()
    transfers, effects, results = set(), set(), set()
    unresolved, unobserved = [], []
    for a in sorted(planned["attempts"]):
        rows = actual.get(a, ())
        if not rows:
            pending.add("attempt_missing")
            unobserved.append(a)
        if any(r["terms"] != planned["terms"] for r in rows):
            issues.add("terms_changed")
        money = {(r["settlement"], r["transfer"]) for r in rows if r["settlement"] != "unknown"}
        applied = {(r["applied"], r["effect"]) for r in rows if r["applied"] is not None}
        if len(money) > 1:
            issues.add("settlement_conflict")
        if len(applied) > 1:
            issues.add("effect_conflict")
        if not money:
            pending.add("settlement_unknown")
        if not applied:
            pending.add("effect_unknown")
        if not money or not applied:
            unresolved.append(a)
        transfers.update(r["transfer"] for r in rows if r["transfer"] is not None)
        effects.update(r["effect"] for r in rows if r["effect"] is not None)
        results.update(r["result"] for r in rows if r["result"] is not None)

    for ids, plural, absent in (
            (transfers, "multiple_transfers", "transfer_unconfirmed"),
            (effects, "multiple_effects", "effect_unconfirmed"),
            (results, "multiple_results", "result_missing")):
        if not ids:
            pending.add(absent)
        elif len(ids) > 1:
            issues.add(plural)
    return dict(order=planned["order"], attempt_count=len(planned["attempts"]),
                distinct_transfers=len(transfers), distinct_effects=len(effects),
                distinct_results=len(results), missing_attempts=unobserved,
                unresolved_attempts=unresolved, conflicts=sorted(issues), gaps=sorted(pending),
                state="conflict" if issues else "unresolved" if pending else "consistent_observations")


def compare(batch):
    """Keep the expected attempt list separate from the reports being checked.

    Each fact is positive evidence supplied by the caller. Null can be resolved
    only by a known fact for that same attempt. Known contradictions never clear
    because a newer report arrived. No last-writer-wins or implicit False values.
    """
    _need(type(batch) is dict and set(batch) == {"orders", "observations"})
    orders, owners = _plan(batch["orders"])
    reports = batch["observations"]
    _need(type(reports) is list and len(reports) <= MAX_REPORTS)
    by_attempt = defaultdict(list)
    used_transfers = defaultdict(set)
    effect_attempts = defaultdict(set)
    for row in reports:
        _report(row)
        order, attempt = row["order"], row["attempt"]
        _need(owners.get(attempt) == order)
        by_attempt[attempt].append(row)
        if row["transfer"] is not None:
            used_transfers[row["transfer"]].add(order)
        if row["effect"] is not None:
            effect_attempts[row["effect"]].add(attempt)
    conflicts = defaultdict(set)
    for group in used_transfers.values():
        if len(group) > 1:
            for order in group:
                conflicts[order].add("transfer_assigned_to_multiple_orders")
    # 'applied' means this attempt executed a new effect. A cache hit has
    # applied=False only when the receiver has confirmed that fact.
    for attempts in effect_attempts.values():
        if len(attempts) > 1:
            for attempt in attempts:
                conflicts[owners[attempt]].add("effect_claimed_by_multiple_attempts")
    decisions = [_inspect(orders[n], by_attempt, conflicts[n]) for n in sorted(orders)]
    return dict(schema=SCHEMA, orders=decisions,
                needs_review=[r["order"] for r in decisions if r["state"] != "consistent_observations"],
                authorizes_replay=False, authorizes_payment=False, authorizes_execution=False,
                delivery_proven=False, exactly_once_proven=False,
                limits="Caller-provided evidence only. Inspect the original seller's authenticated "
                       "records. Keep payment and execution on hold under uncertainty.")


def _pairs(pairs):
    out = dict(pairs)
    _need(len(out) == len(pairs))
    return out


def _invalid(_):
    raise ValueError("invalid number")


def decode(data):
    """Read a byte-limited UTF-8 JSON document without duplicate fields."""
    _need(type(data) is bytes and 0 < len(data) <= MAX_INPUT)
    try:
        return json.loads(data.decode("utf-8"), object_pairs_hook=_pairs,
                          parse_float=_invalid, parse_constant=_invalid)
    except (RecursionError, ValueError) as error:
        raise ValueError("invalid input") from error


def main():
    try:
        _need(len(sys.argv) == 1)
        outcome = compare(decode(sys.stdin.buffer.read(MAX_INPUT + 1)))
    except (ValueError, OSError):
        print(json.dumps(dict(state="invalid_input", authorizes_replay=False, authorizes_payment=False,
                              authorizes_execution=False, delivery_proven=False, exactly_once_proven=False)))
        return 2
    print(json.dumps(outcome, sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
