"""Check whether ONE worker retains both halves of a recovery path.

Local planning only. No network, request payloads, credentials or permissions
created. Labels reference a private verifier's exact scope and principals.
Python 3.10 or newer. Supply decoded, duplicate-key-checked JSON values.
"""

_NO = dict(authorizes_payment=False, authorizes_signature=False, authorizes_status_read=False,
           authorizes_replay=False, proves_delivery=False)
_MAX = 2**53 - 1
_MODES = ("public_read", "session", "wallet_message", "payer_session", "payment_only",
          "resubmit", "unknown")
_STAGES = ("status", "result")


class _Hold(Exception):
    pass


def _need(condition, reason):
    if not condition:
        raise _Hold(reason)


def _fields(data, keys):
    _need(type(data) is dict and data.keys() == set(keys.split()), "shape")


def _int(n, minimum=0, cap=_MAX):
    _need(type(n) is int and minimum <= n <= cap, "number")
    return n


def _choice(v, options):
    _need(type(v) is str and v in options, "category")
    return v


def _flag(f):
    _need(type(f) is bool, "flag")
    return f


def _route(rule, at, through):
    _fields(rule, "method fee bound read_only opens closes")
    mode = _choice(rule["method"], _MODES)
    price = _choice(rule["fee"], ("free", "metered", "unknown"))
    bound = _flag(rule["bound"])
    safe = _flag(rule["read_only"])
    start, stop = _int(rule["opens"]), _int(rule["closes"])
    if not bound or not safe:
        return "unverified_route"
    if mode in ("resubmit", "payment_only", "unknown"):
        return "no_read_method"
    if price != "free":
        return "fee_" + price
    if not start <= at or not through < stop:
        return "outside_route_window"
    return None


def _eligibility(member, key, scope, principal, rule, blocked, lo, hi):
    proof = member[key]
    if proof is None:
        return blocked or "no_evidence"
    _fields(proof, "worker scope principal stage method valid_from expires verified")
    owner = _int(proof["worker"], 1, 32)
    binding = _int(proof["scope"], 1)
    subject = _int(proof["principal"], 1)
    method = _choice(proof["method"], _MODES)
    stage = _choice(proof["stage"], _STAGES)
    valid = _flag(proof["verified"])
    start, end = _int(proof["valid_from"]), _int(proof["expires"])
    if blocked:
        return blocked
    if not member["available"]:
        return "worker_offline"
    if not valid:
        return "no_evidence"
    if (owner, binding, subject, stage) != (member["worker"], scope, principal, key):
        return "wrong_binding"
    if method != rule["method"]:
        return "method_mismatch"
    if not start <= lo or not hi < end:
        return "outside_access_window"
    return "covered"


def _check(data):
    _fields(data, "scope principal now uncertainty budget locator outcome status result workers")
    scope, principal = _int(data["scope"], 1), _int(data["principal"], 1)
    now, skew, duration = _int(data["now"]), _int(data["uncertainty"]), _int(data["budget"], 1)
    lo, hi = _int(now - skew), _int(now + skew + duration)
    location = _choice(data["locator"], ("task_id", "client_key", "pointer_only", "missing", "resubmit"))
    outcome = _choice(data["outcome"], ("open", "unavailable", "delivered", "conflict"))
    workers = data["workers"]
    _need(type(workers) is list and 1 <= len(workers) <= 32, "workers")

    # The time budget must cover the entire read chain, including backoff.
    # A worker must be able to finish before both route and access expire.
    blocked = {k: _route(data[k], lo, hi) for k in _STAGES}
    if location in ("missing", "resubmit"):
        blocked = dict.fromkeys(_STAGES, "no_read_locator")
    if outcome != "open":
        blocked = dict.fromkeys(_STAGES, "outcome_" + outcome)

    per_worker = {}
    for member in workers:
        _fields(member, "worker available status result")
        who = _int(member["worker"], 1, 32)
        _need(who not in per_worker, "duplicate_worker")
        _flag(member["available"])
        per_worker[who] = {k: _eligibility(member, k, scope, principal, data[k],
                                           blocked[k], lo, hi) for k in _STAGES}
    status = {n for n, values in per_worker.items() if values["status"] == "covered"}
    result = {n for n, values in per_worker.items() if values["result"] == "covered"}
    capable = status & result
    if outcome != "open":
        state = "stop_" + outcome
    elif not capable:
        state = "split_access" if status and result else "incomplete"
    elif len(capable) == 1:
        state = "single_worker"
    else:
        state = "multiple_workers"
    return dict(state=state, through=hi, status_workers=sorted(status),
                result_workers=sorted(result), complete_workers=sorted(capable),
                survives_one_worker_loss=len(capable) > 1,
                details=[dict(worker=i, **per_worker[i]) for i in sorted(per_worker)], **_NO)


def assess(snapshot):
    """A plan is conditional on the trusted caller's verified private state.

    The result reports coverage only. Never dispatch, share keys or spend
    based on this comparison. Invalid input suppresses all coverage claims.
    """
    try:
        return _check(snapshot)
    except _Hold as exc:
        return dict(state="hold", reason=str(exc), **_NO)
