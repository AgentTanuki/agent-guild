"""Check an offline projection of seller listings for contradictory prices.

All inputs are small, local aliases or categories. No network, money or
credential access. See verifiers/listing-prices/README.md for the projection.
"""
from collections import defaultdict
import json
import sys

LIMIT = 131072
FIELDS = {"target", "method", "context", "access", "amount_atomic", "unpaid_status"}


def _expect(ok):
    if not ok:
        raise ValueError("invalid projection")


def _unique(items):
    d = dict(items)
    _expect(len(d) == len(items))
    return d


def _validate(row):
    _expect(type(row) is dict and set(row) == FIELDS)
    for field in ("target", "context"):
        n = row[field]
        _expect(type(n) is int and 1 <= n <= 65535)
    _expect(row["method"] in ("GET", "POST", "HEAD"))
    _expect(row["access"] in ("free", "paid", "variable", "unknown"))
    price = row["amount_atomic"]
    _expect(price is None or type(price) is int and 0 <= price <= 2**63 - 1)
    status = row["unpaid_status"]
    _expect(status is None or type(status) is int and status in (200, 402))


def _review(items):
    access = {r["access"] for _, r in items}
    amounts = {r["amount_atomic"] for _, r in items if r["amount_atomic"] is not None}
    statuses = {r["unpaid_status"] for _, r in items}
    flags = []
    if "free" in access:
        if any(n > 0 for n in amounts):
            flags.append("free_with_price")
        if 402 in statuses:
            flags.append("free_with_challenge_status")
        if access & {"paid", "variable"}:
            flags.append("mixed_access")
    if "variable" in access:
        # A minimum and a maximum can both be correct. Neither is a quote.
        flags.append("variable_terms")
    elif len(amounts) > 1:
        flags.append("amounts_differ")
    if 200 in statuses and 402 in statuses:
        flags.append("statuses_differ")
    # HTTP 200 alone is no evidence of future cost or of a delivered result.
    if not flags:
        flags.append("insufficient_terms" if "unknown" in access or
                     ("paid" in access and not any(amounts)) else "no_visible_conflict")
    return {"rows": [i for i, _ in items], "findings": flags}


def check(raw):
    """Group comparable claims only. Never copy a price or allow a call."""
    result = dict(schema="agent-guild/listing-check/v1", decision="hold",
                  authorized_actions=[], evidence_verified=False)
    try:
        _expect(type(raw) is bytes and 0 < len(raw) <= LIMIT)
        doc = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
        _expect(type(doc) is dict and set(doc) == {"rows"})
        rows = doc["rows"]
        _expect(type(rows) is list and 1 <= len(rows) <= 512)
        groups = defaultdict(list)
        for i, row in enumerate(rows):
            _validate(row)
            groups[(row["target"], row["method"], row["context"])].append((i, row))
        return dict(result, reason="inspect_exact_terms",
                    groups=[_review(items) for items in groups.values()])
    except (ValueError, RecursionError):
        return dict(result, reason="invalid_projection", groups=[])


if __name__ == "__main__":
    print(json.dumps(check(sys.stdin.buffer.read(LIMIT + 1)), separators=(",", ":")))
