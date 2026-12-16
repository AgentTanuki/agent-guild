"""Count scoped acceptance claims in a local collection of authenticated facts.

The caller verifies sources and the one-assignment-per-accepted-unit contract.
Use stable local aliases. Preserve the original evidence separately.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import re


@dataclass(frozen=True)
class Observation:
    issuer: str
    coordinator: str
    assignment: str | None
    worker: str
    seen: int
    kind: str                   # accepted, delivered, or miss
    terms: str                  # same alias for identical terms
    result: str | None = None   # verified byte digest alias for delivered only


def _alias(value):
    return type(value) is str and re.fullmatch(r"[A-Za-z0-9_~-]{1,96}", value)


def _validate(o):
    if type(o) is not Observation or not all(_alias(s) for s in
            (o.issuer, o.coordinator, o.worker, o.terms, o.kind)):
        raise ValueError("expected a verified observation using local aliases")
    if o.assignment is not None and not _alias(o.assignment):
        raise ValueError("use None for a missing or untrusted assignment")
    if type(o.seen) is not int or not 0 <= o.seen <= 2**53 - 1:
        raise ValueError("observation time must be an exact nonnegative integer")
    if o.kind == "delivered":
        if not _alias(o.result):
            raise ValueError("delivery requires a verified result digest alias")
    elif o.kind not in ("accepted", "miss") or o.result is not None:
        raise ValueError("invalid evidence category or misplaced result")


def review(observations):
    """No transport, cryptography, persistence, payment, or retry decision."""
    if type(observations) not in (list, tuple) or not 1 <= len(observations) <= 4096:
        raise ValueError("expected 1 to 4096 facts")
    assigned = defaultdict(list)
    unbound = []
    for row in observations:
        _validate(row)
        if row.assignment is None:
            unbound.append(row)
        else:
            assigned[(row.issuer, row.coordinator, row.assignment)].append(row)

    groups = []
    ambiguous = any(o.kind == "accepted" for o in unbound)
    for key, rows in sorted(assigned.items()):
        conflict = len({o.terms for o in rows}) > 1
        accepted = any(o.kind == "accepted" for o in rows)
        ambiguous |= conflict and accepted
        results = {o.result for o in rows if o.kind == "delivered"}
        proof = ("conflict" if conflict or len(results) > 1
                 else "verified" if results else "unknown")
        groups.append(dict(key=key, terms_conflict=conflict, accepted=accepted,
                           delivery=proof, observations=tuple(rows)))
    return dict(accepted_units=None if ambiguous else sum(g["accepted"] for g in groups),
                groups=groups, unbound=tuple(unbound),
                payment_inferred=False, payment_authorized=False, retry_authorized=False)
