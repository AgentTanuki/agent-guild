"""Local reconciliation of split payouts and shared transfers, Python 3.10+.

Only numeric aliases belong in these byte strings. Independently authenticate
the plan, the records, their coverage, the scope and the alias mappings first.
No result proves ownership, permits a payment or authorizes a journal entry.
"""
from collections import Counter, defaultdict
from hashlib import sha256
import re

VERSION = "agent-guild/allocations/v1"
PLAN = b"scope,job,role,recipient,units"
EVENTS = b"scope,receipt,position,recipient,units"
SPLITS = b"scope,receipt,position,job,role,units"
ROWS = 1024
SIZE = 131072
_PIN = re.compile(r"[0-9a-f]{64}")
_ID = re.compile(rb"(?:0|[1-9][0-9]{0,8})")
_UNITS = re.compile(rb"[1-9][0-9]{0,29}")


class _Invalid(ValueError):
    pass


def _check(ok, reason):
    if not ok:
        raise _Invalid(reason)


def _pin(value):
    return type(value) is str and _PIN.fullmatch(value) is not None


def _table(data, header):
    _check(type(data) is bytes and 0 < len(data) <= SIZE and
           data.endswith(b"\n") and b"\r" not in data, "invalid_table")
    heading, *rows = data[:-1].split(b"\n", ROWS + 1)
    _check(heading == header and len(rows) <= ROWS, "invalid_table")
    _check(rows or header == EVENTS, "empty_table")
    width = len(header.split(b","))
    for row in rows:
        fields = row.split(b",", width)
        _check(len(fields) == width, "invalid_table")
        for i, field in enumerate(fields[:-1]):
            zero_allowed = i == 2 and header != PLAN
            _check(_ID.fullmatch(field) and (zero_allowed or field != b"0"), "invalid_label")
        _check(_UNITS.fullmatch(fields[-1]), "invalid_units")
        yield tuple(map(int, fields))


def _read(plan, events):
    jobs = {}
    scope = None
    for s, job, role, recipient, units in _table(plan, PLAN):
        scope = scope or s
        _check(scope == s, "crossed_scopes")
        _check((job, role) not in jobs, "repeated_assignment")
        jobs[job, role] = (recipient, units)
    sent = {}
    conflicts = set()
    copies = 0
    for s, receipt, pos, recipient, units in _table(events, EVENTS):
        _check(scope == s, "crossed_scopes")
        key = receipt, pos
        value = recipient, units
        if key in sent:
            if sent[key] != value:
                conflicts.add(key)
            else:
                copies += 1
        else:
            sent[key] = value
    return scope, jobs, sent, copies, sorted(conflicts)


def _matrix(data, scope):
    amounts = {}
    for s, receipt, pos, job, role, units in _table(data, SPLITS):
        _check(scope == s, "crossed_scopes")
        cell = ((receipt, pos), (job, role))
        _check(cell not in amounts, "repeated_allocation")
        amounts[cell] = units
    return amounts


def _commit(plan, scope, sent, allocation, context):
    _check(_pin(context), "invalid_context")
    h = sha256()
    # The plan and allocation are exact byte records. Events are a set, since
    # independent readers can overlap and can encounter them in any order.
    canonical = EVENTS + b"\n" + b"".join(
        f"{scope},{receipt},{pos},{recipient},{units}\n".encode("ascii")
        for (receipt, pos), (recipient, units) in sorted(sent.items())
    )
    for part in (VERSION.encode("ascii"), bytes.fromhex(context), plan, canonical, allocation):
        h.update(len(part).to_bytes(8, "big"))
        h.update(part)
    return h.hexdigest()


def source_digest(plan, events, allocation, context_sha256):
    """Digest for the issuer to retain at allocation time. No truth check.

    Bind the private order and event alias map, payer, time window, chain,
    asset, units and original records in the external context. Do not use a
    freshly computed digest as independent evidence in a later investigation.
    """
    scope, _, sent, _, conflicts = _read(plan, events)
    _check(not conflicts, "conflicting_event")
    _matrix(allocation, scope)
    return _commit(plan, scope, sent, allocation, context_sha256)


def _groups(table):
    groups = defaultdict(list)
    total = Counter()
    for key in sorted(table):
        recipient, units = table[key]
        groups[recipient].append(list(key))
        total[recipient] += units
    return groups, total


def _differences(table, assigned):
    return [
        dict(key=list(key), allocated_minus_required=str(assigned[key] - table[key][1]))
        for key in sorted(table) if assigned[key] != table[key][1]
    ]


def _conservation(jobs, sent, amounts):
    incoming = Counter()
    outgoing = Counter()
    for event, job in sorted(amounts):
        _check(event in sent, "unknown_event")
        _check(job in jobs, "unknown_assignment")
        _check(sent[event][0] == jobs[job][0], "different_recipient")
        units = amounts[event, job]
        incoming[job] += units
        outgoing[event] += units
    return _differences(jobs, incoming), _differences(sent, outgoing)


def _example_cell(jobs, sent, job, event, total):
    # Conditional only. If all value belongs here and any matching recipient
    # split is allowed, a cell ranges from max(0, row + col - total) to
    # min(row, col). Both endpoints have integral completions.
    row, col = jobs[tuple(job)][1], sent[tuple(event)][1]
    return dict(assignment=job, event=event,
                min_units=str(max(0, row + col - total)), max_units=str(min(row, col)))


def compare(plan, events, protected_plan_sha256, *, allocation=None,
            context_sha256=None, protected_record_sha256=None):
    """Report deltas or check an independently retained allocation. Always hold.

    All units in JSON output are decimal strings. Each scope has just one
    payer, chain, asset, unit, alias map and accounting window. Check these
    outside the library. Even a uniquely possible split is not evidence that
    the selected payments were made for the selected orders.
    """
    out = dict(version=VERSION, decision="hold", authorized_actions=[],
               bookable_units=None, source_verified=False, ownership_verified=False,
               coverage_verified=False, transfer_verified=False)
    try:
        _check(type(plan) is bytes and len(plan) <= SIZE, "invalid_table")
        _check(_pin(protected_plan_sha256) and sha256(plan).hexdigest() == protected_plan_sha256,
               "untrusted_plan")
        scope, jobs, sent, copies, conflicts = _read(plan, events)
        if conflicts:
            return dict(out, reason="conflicting_event", events=[list(c) for c in conflicts])
        required, due = _groups(jobs)
        observed, paid = _groups(sent)
        recipients = []
        for who in sorted(due.keys() | paid.keys()):
            row = dict(recipient=who, due=str(due[who]), observed=str(paid[who]),
                       observed_minus_due=str(paid[who] - due[who]),
                       assignments=required[who], events=observed[who])
            if due[who] == paid[who] and allocation is None:
                row["if_all_related_unrestricted_split"] = _example_cell(
                    jobs, sent, required[who][0], observed[who][0], due[who])
            recipients.append(row)
        out.update(recipients=recipients, event_count=len(sent), repeated_rows=copies,
                   assignment_count=len(jobs), totals_equal=sum(paid.values()) == sum(due.values()),
                   recipient_totals_equal=due == paid)
        if allocation is None:
            _check(context_sha256 is None and protected_record_sha256 is None, "missing_record")
            reason = "allocation_unknown" if due == paid else "recipient_difference"
            return dict(out, reason=reason)
        _check(_pin(protected_record_sha256), "untrusted_record")
        amounts = _matrix(allocation, scope)
        _check(_commit(plan, scope, sent, allocation, context_sha256) == protected_record_sha256,
               "record_mismatch")
        missing_jobs, missing_events = _conservation(jobs, sent, amounts)
        if missing_jobs or missing_events:
            return dict(out, reason="allocation_difference", assignment_deltas=missing_jobs,
                        event_deltas=missing_events)
        return dict(out, reason="supplied_allocation_balances", allocation_rows=len(amounts))
    except _Invalid as exc:
        return dict(out, reason=str(exc))
