"""Screen one unpaid entry into an open contest. No I/O, authority or identity transfer."""
from __future__ import annotations

import json
import re

STEPS = ("listing", "delivery", "award")
VERSION = "agent-guild/job-route/v1"


def _check(ok):
    if not ok:
        raise ValueError("invalid job-route data")


def _fields(d, *keys):
    _check(type(d) is dict and set(d) == set(keys))


def _count(value):
    _check(type(value) is int and 0 <= value < 2**53)
    return value


def _label(value):
    _check(type(value) is str and re.fullmatch("[a-z][a-z0-9_]{0,30}", value))
    return value


def _labels(seq):
    _check(type(seq) is list and len(seq) <= 48)
    unique = {_label(x) for x in seq}
    _check(len(unique) == len(seq))
    return unique


def _rows(seq, *fields):
    _check(type(seq) is list and 1 <= len(seq) <= 32)
    result = {}
    for row in seq:
        _fields(row, "id", *fields)
        key = _label(row["id"])
        _check(key not in result)
        result[key] = row
    return result


def parse(data):
    """Decode one bounded UTF-8 JSON document. Reject duplicates at every depth."""
    def obj(pairs):
        d = dict(pairs)
        _check(len(d) == len(pairs))
        return d

    def reject(_):
        raise ValueError("integer required")

    _check(type(data) is bytes and 0 < len(data) <= 65536)
    try:
        job = json.loads(data.decode("utf-8"), object_pairs_hook=obj,
                         parse_constant=reject, parse_float=reject)
        _check(type(job) is dict)
        return job
    except (ValueError, RecursionError):
        raise ValueError("invalid job-route JSON") from None


def screen(job, *, now, max_age):
    """Local review, one worker per complete route. Supply the clock from local policy."""
    _fields(job, "schema", "observed", "deadline", "window", "terms", "fee_rule",
            "total", "workers", "routes")
    _check(job["schema"] == VERSION)
    _check(job["window"] in ("open", "closed", "unknown"))
    _check(job["terms"] in ("eligible_award", "other_asset", "unpaid", "conflict", "unknown"))
    _check(job["fee_rule"] in ("contest_5_50", "no_fee", "unknown"))
    _check(0 < _count(max_age) and _count(job["observed"]) <= _count(now))
    deadline = job["deadline"]
    total = job["total"]
    if total is not None:
        _count(total)
    if deadline is not None:
        _count(deadline)
    workers = _rows(job["workers"], "capabilities", "entries")
    routes = _rows(job["routes"], *STEPS)
    flags = []
    if now - job["observed"] >= max_age:
        flags.append("stale")
    if deadline is None or now >= deadline:
        flags.append("deadline_unknown" if deadline is None else "expired")
    if job["window"] != "open":
        flags.append("window_" + job["window"])
    if job["terms"] != "eligible_award":
        flags.append("terms_" + job["terms"])
    gates = {}
    for name, route in sorted(routes.items()):
        gates[name] = {s: None if route[s] is None else _labels(route[s]) for s in STEPS}

    known = [w["entries"] for w in workers.values() if w["entries"] is not None]
    _check(sum(_count(n) for n in known) < 2**53)
    _check(total is None or sum(known) <= total)
    comparisons = []
    for worker_id, worker in sorted(workers.items()):
        caps = _labels(worker["capabilities"])
        own = worker["entries"]
        reasons = flags.copy()
        remaining = None
        if job["fee_rule"] == "unknown":
            reasons.append("fee_unknown")
        if job["fee_rule"] == "contest_5_50":
            if own is not None and own >= 100:
                reasons.append("worker_limit")
            if (own is not None and own >= 5) or (total is not None and total >= 50):
                reasons.append("outside_free_allowance")
                remaining = 0
            elif own is None or total is None:
                reasons.append("counts_unknown")
            else:
                remaining = min(5 - own, 50 - total)
        for name, gate in gates.items():
            missing = {s: sorted(needs - caps) for s, needs in gate.items()
                       if needs is not None and not needs <= caps}
            unknown = [s for s in STEPS if gate[s] is None]
            comparisons.append(dict(worker=worker_id, route=name, reasons=reasons.copy(),
                                    missing=missing, unknown=unknown, free_upper_bound=remaining,
                                    recheck_candidate=not (unknown or reasons or missing)))
    return dict(schema=VERSION, decision="hold", authorized_actions=[],
                reserved_entries=0, comparisons=comparisons)
