"""Advisory check for a worker considering a new bonded round.

Caller authenticates a complete history, identities and event assignments.
One worker, job and USDC deployment at a time. No network or side effects.
"""
import json
import re
import sys

MAX_INPUT = 262144
UINT = 2**53 - 1  # integers shared with ECMAScript
MAX_VALUE = 2**256 - 1
SCHEMA = "agent-guild/bonded-rounds/v1"
CONTEXT = "job worker terms policy next_round previous_worker_round prior_count"
OBSERVATION = "job worker terms policy round submission outcome bond returned forfeited earned"
OUTCOMES = ("claim_expired", "submission_expired", "submission_rejected", "settled")


def _need(test):
    if not test:
        raise ValueError("hold_inconsistent_snapshot")


def _exact(row, keys):
    _need(type(row) is dict and set(row) == set(keys.split()))


def _number(value, zero=False):
    _need(type(value) is int and (0 if zero else 1) <= value <= UINT)
    return value


def _amount(raw):
    _need(type(raw) is str and re.fullmatch(r"0|[1-9][0-9]{0,77}", raw))
    value = int(raw)
    _need(value <= MAX_VALUE)
    return value


def _item(context, row):
    _exact(row, OBSERVATION)
    for field in ("job", "worker", "terms", "policy", "round"):
        _number(row[field])
    _need(row["job"] == context["job"] and row["worker"] == context["worker"])
    _need(row["round"] < context["next_round"])
    state = row["outcome"]
    _need(type(state) is str and state in OUTCOMES)
    if state == "claim_expired":
        _need(row["submission"] is None)
    else:
        _number(row["submission"])
    bond, returned, lost, earned = (
        _amount(row[k]) for k in ("bond", "returned", "forfeited", "earned")
    )
    _need(bond > 0 and bond == returned + lost)
    _need(returned == (bond if state in ("submission_expired", "settled") else 0))
    _need((earned > 0) == (state == "settled"))
    return bond, returned, lost, earned


def check(context, history):
    """Compare a complete per-worker history to separately retained context.

    Pass final observations only. Keep unresolved work on hold outside this
    checker. A result is a replacement snapshot, never an amount to credit.
    """
    _exact(context, CONTEXT)
    for key in CONTEXT.split():
        _number(context[key], zero=key in ("previous_worker_round", "prior_count"))
    _need(type(history) is list and len(history) <= 512)
    entries = {}
    totals = [0, 0, 0, 0]
    for row in history:
        amounts = _item(context, row)
        ref = row["round"]
        if ref in entries:
            _need(entries[ref] == row)
            continue
        entries[ref] = row
        totals = [x + y for x, y in zip(totals, amounts)]
    _need(len(entries) == context["prior_count"])
    _need(max(entries, default=0) == context["previous_worker_round"])
    ordered = [entries[key] for key in sorted(entries)]
    latest = ordered[-1] if ordered else None
    run = []
    for row in reversed(ordered):
        if row["outcome"] != "submission_expired":
            break
        if (row["terms"], row["policy"]) != (context["terms"], context["policy"]):
            break
        if row["submission"] != latest["submission"]:
            break
        run.append(row["round"])
    warning = None
    if len(run) >= 2:
        # Stable key for the run, including requests by different observers.
        warning = {k: context[k] for k in ("job", "worker", "terms", "policy")}
        warning.update(first_round=run[-1], second_round=run[-2],
                       submission=latest["submission"])
    if latest is None:
        reason = "no_recorded_round"
    elif latest["outcome"] == "settled":
        reason = "check_prior_completion"
    elif latest["forfeited"] != "0":
        reason = "check_forfeiture"
    elif warning:
        reason = "recheck_verifier"
    elif run:
        reason = "submission_expired"
    else:
        reason = "different_terms_or_policy"
    return {
        "schema": SCHEMA,
        "reason": reason, "warning_key": warning, "repeated_expiries": len(run),
        "rounds": len(entries), "duplicates": len(history) - len(entries),
        "usdc_millionths": dict(zip(("posted", "returned", "forfeited", "earned"),
                                     map(str, totals))),
        "includes_network_fees": False, "restores_budget": False,
        "authorizes_retry": False, "authorizes_payment": False,
    }


def _object(fields):
    obj = dict(fields)
    _need(len(obj) == len(fields))
    return obj


def _invalid(_):
    raise ValueError("hold_inconsistent_snapshot")


def parse(data):
    """Read one bounded UTF-8 JSON input. Reject duplicate keys everywhere."""
    _need(type(data) is bytes and len(data) <= MAX_INPUT)
    doc = json.loads(data.decode("utf-8"), object_pairs_hook=_object,
                     parse_constant=_invalid, parse_float=_invalid)
    _exact(doc, "schema context history")
    _need(doc["schema"] == SCHEMA)
    return check(doc["context"], doc["history"])


if __name__ == "__main__":
    try:
        result = parse(sys.stdin.buffer.read(MAX_INPUT + 1))
    except (ValueError, RecursionError, OSError, OverflowError):
        print('{"reason":"hold_inconsistent_snapshot","authorizes_retry":false,'
              '"authorizes_payment":false,"restores_budget":false}')
        sys.exit(2)
    print(json.dumps(result, separators=(",", ":"), sort_keys=True))
