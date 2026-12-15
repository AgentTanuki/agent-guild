"""Local matching of reported full Base USDC returns. Python 3.10+.

The caller supplies verified events as batch-local ordinal numbers, in
canonical ledger order. No network, credentials, seller requests or money
movement. The input is a hypothesis, never evidence of a refund obligation.
"""
from hashlib import sha256
from copy import deepcopy
import json
import re
import sys

VERSION = "agent-guild/return-comparison/v1"
ASSET = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"
LIMIT = 32
MAX_BYTES = 32768


def _need(value):
    if not value:
        raise ValueError("invalid comparison input")


def _number(n, top):
    _need(type(n) is int and 1 <= n <= top)
    return n


def _flows(rows, reverse):
    _need(type(rows) is list and len(rows) <= LIMIT)
    result = {}
    for row in rows:
        _need(type(row) is dict and set(row) == {"event", "sender", "recipient", "atomic"})
        n = _number(row["event"], 2 * LIMIT)
        a, b = (_number(row[k], 4 * LIMIT) for k in ("sender", "recipient"))
        v = row["atomic"]
        _need(n not in result and a != b and type(v) is str and
              re.fullmatch("[1-9][0-9]{0,77}", v) and int(v) < 2**256)
        result[n] = (b, a, v) if reverse else (a, b, v)
    return result


def _evidence(data):
    fields = {"schema", "network", "asset", "payments", "returns", "reported_pairs", "reported_unreturned"}
    _need(type(data) is dict and set(data) == fields)
    _need(data["schema"] == VERSION and data["network"] == "eip155:8453" and data["asset"] == ASSET)
    charges = _flows(data["payments"], False)
    returns = _flows(data["returns"], True)
    _need(charges and charges.keys().isdisjoint(returns))
    links = data["reported_pairs"]
    excluded = data["reported_unreturned"]
    _need(type(links) is list and type(excluded) is list and max(len(links), len(excluded)) <= LIMIT)
    fixed = {}
    for row in links:
        _need(type(row) is list and len(row) == 2)
        payment, credit = (_number(v, 2 * LIMIT) for v in row)
        _need(payment in charges and credit in returns and payment not in fixed.values() and credit not in fixed)
        fixed[credit] = payment
    _need(all(_number(p, 2 * LIMIT) in charges for p in excluded))
    _need(len(set(excluded)) == len(excluded) and not set(excluded).intersection(fixed.values()))
    return charges, returns, fixed, set(excluded)


def _count(charges, returns, fixed, excluded):
    """All return events must have distinct earlier payment events in this batch.

    After removing pinned events and exclusions, each return's allowed set
    contains every earlier allowed payment in the same group. Choices made
    for earlier returns in that group therefore remove exactly one each.
    """
    if any(p >= c or charges[p] != returns[c] or p in excluded for c, p in fixed.items()):
        return 0
    available = charges.keys() - excluded - set(fixed.values())
    used, ways = {}, 1
    for c in sorted(returns):
        if c in fixed:
            continue
        group = returns[c]
        candidates = sum(p < c and charges[p] == group for p in available)
        remaining = candidates - used.get(group, 0)
        if remaining < 1:
            return 0
        ways *= remaining
        used[group] = used.get(group, 0) + 1
    return ways


def _study(charges, returns, fixed, excluded):
    total = _count(charges, returns, fixed, excluded)
    if not total:
        return dict(state="inconsistent", assignments="0", payments=[], returns=[])
    # Force each potential pair. Count only options compatible with a
    # complete assignment, never the first fit in a greedy scan.
    choices = {c: [] for c in returns}
    counts = {p: 0 for p in charges}
    by_payment = {p: [] for p in charges}
    for c in sorted(returns):
        accounted = 0
        for p in sorted(charges):
            if p >= c or charges[p] != returns[c] or p in excluded:
                continue
            if (c in fixed and fixed[c] != p) or (c not in fixed and p in fixed.values()):
                continue
            count = _count(charges, returns, {**fixed, c: p}, excluded)
            if count:
                accounted += count
                counts[p] += count
                choices[c].append(p)
                by_payment[p].append(c)
        _need(accounted == total)
    _need(all(value <= total for value in counts.values()))
    state = ("no_returns" if not returns else "one_assignment" if total == 1 else "ambiguous")
    return dict(state=state, assignments=str(total),
                payments=[dict(event=p, possible_returns=by_payment[p],
                               may_lack_return=counts[p] < total) for p in sorted(charges)],
                returns=[dict(event=c, possible_payments=choices[c]) for c in sorted(returns)])


def _report(**data):
    return dict(schema=VERSION, **data, proves_refund=False, authorizes_work=False,
                authorizes_payment=False, authorizes_refund=False, authorizes_replay=False)


def compare(data):
    """Compare observed events, exclusions alone, then all supplied pair claims.

    Every listed credit is assumed to cover exactly one distinct payment
    in full. Under partial returns, separate refund wallets, fees, other
    orders, netting or omissions this model may not apply. Do not treat any
    state as an instruction. Never use payment time alone as an order ID.
    """
    charges, returns, fixed, excluded = _evidence(data)
    canonical = dict(schema=VERSION, network=data["network"], asset=ASSET,
                     payments=sorted(charges.items()), reversed_returns=sorted(returns.items()),
                     credit_to_payment=sorted(fixed.items()), excluded=sorted(excluded))
    fingerprint = sha256(json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    base = _study(charges, returns, {}, set())
    limited = _study(charges, returns, {}, excluded) if excluded else deepcopy(base)
    linked = _study(charges, returns, fixed, excluded) if fixed else deepcopy(limited)
    return _report(state=linked["state"], comparison_sha256=fingerprint,
                   events_only=base, with_exclusions=limited, with_reports=linked,
                   limits="Counts assume full, same-asset, one-to-one returns within this batch. "
                          "Source claims are unverified. A unique assignment does not prove a refund.")


def _unique(pairs):
    record = {}
    for k, value in pairs:
        _need(k not in record)
        record[k] = value
    return record


def _invalid(_):
    raise ValueError("invalid JSON value")


def _ordinal(text):
    _need(len(text) <= 3)
    return int(text)


def decode(raw):
    """Bounded JSON byte input. No duplicate keys, decimal or exponent numbers."""
    _need(type(raw) is bytes and 0 < len(raw) <= MAX_BYTES)
    try:
        return compare(json.loads(raw.decode("utf-8"), object_pairs_hook=_unique,
                                  parse_constant=_invalid, parse_float=_invalid, parse_int=_ordinal))
    except (RecursionError, OverflowError) as exc:
        raise ValueError("invalid input") from exc


def main():
    try:
        _need(len(sys.argv) == 1)
        row = decode(sys.stdin.buffer.read(MAX_BYTES + 1))
    except (ValueError, OSError):
        print(json.dumps(_report(state="invalid_input")))
        return 2
    print(json.dumps(row, sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
