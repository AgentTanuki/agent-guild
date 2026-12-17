"""Compare assignment payouts under one protected scope. Python 3.10+, offline.

Inputs are byte strings of local integer labels, never credentials. The caller
must authenticate both sources, their coverage, the common scope and the
mapping between each assignment and its transfer. No result grants authority.
"""
from collections import Counter
from hashlib import sha256
import re

VERSION = "agent-guild/role-payouts/v1"
PLAN = b"scope,job,role,recipient,units"
PAID = PLAN + b",receipt,position"
LIMIT = 1024
LABEL = re.compile(rb"(?:0|[1-9][0-9]{0,8})")
AMOUNT = re.compile(rb"[1-9][0-9]{0,29}")
PIN = re.compile(r"[a-f0-9]{64}")


class _Invalid(ValueError):
    pass


def _require(ok, tag):
    if not ok:
        raise _Invalid(tag)


def _read(data, expected, observed):
    _require(type(data) is bytes and 0 < len(data) <= 131072, "invalid_table")
    _require(data.endswith(b"\n") and b"\r" not in data, "invalid_table")
    header, *rows = data[:-1].split(b"\n")
    _require(header == expected and 1 <= len(rows) <= LIMIT, "invalid_table")
    seen = set()
    scope = None
    payments = {}
    for raw in rows:
        fields = raw.split(b",")
        _require(len(fields) == (7 if observed else 5), "invalid_table")
        for i, cell in enumerate(fields):
            if i == 4:
                _require(AMOUNT.fullmatch(cell), "invalid_amount")
            else:
                _require(LABEL.fullmatch(cell) and (i == 6 or cell != b"0"), "invalid_label")
        s, job, role, who, units, *event = map(int, fields)
        if scope is None:
            scope = s
        _require(s == scope, "crossed_scopes")
        _require((job, role) not in payments, "duplicate_slot")
        if observed:
            _require(tuple(event) not in seen, "reused_event")
            seen.add(tuple(event))
        payments[job, role] = (who, units)
    return scope, payments


def _margins(rows):
    # Keep counts per amount as well as monetary totals. Even these can agree
    # when funds reached the wrong recipients for particular jobs.
    roles = Counter((job, role, amount) for (job, role), (_, amount) in rows.items())
    wallets = Counter((who, role, amount) for (_, role), (who, amount) in rows.items())
    return roles, wallets


def compare(expected, observed, protected_sha256):
    """Return a review decision with local job and role labels. Never pay or book."""
    out = dict(version=VERSION, decision="hold", authorized_actions=[],
               transfer_verified=False, coverage_verified=False, bookable_units=None)
    try:
        _require(type(expected) is bytes and 0 < len(expected) <= 131072, "invalid_table")
        _require(type(protected_sha256) is str and PIN.fullmatch(protected_sha256) and
                 sha256(expected).hexdigest() == protected_sha256, "untrusted_plan")
        a, plan = _read(expected, PLAN, False)
        b, actual = _read(observed, PAID, True)
        _require(a == b, "crossed_scopes")
    except _Invalid as e:
        return dict(out, reason=str(e))
    absent = [list(k) for k in sorted(plan.keys() - actual.keys())]
    extra = [list(k) for k in sorted(actual.keys() - plan.keys())]
    changed = [list(k) for k in sorted(plan.keys() & actual.keys()) if plan[k] != actual[k]]
    same_margins = _margins(plan) == _margins(actual)
    if absent or extra:
        reason = "different_slots"
    elif changed:
        reason = "hidden_swap" if same_margins else "different_payouts"
    else:
        reason = "same_supplied_pairs"
    return dict(out, reason=reason, expected_rows=len(plan), observed_rows=len(actual),
                marginal_counts_match=same_margins, missing=absent, unexpected=extra,
                changed=changed)
