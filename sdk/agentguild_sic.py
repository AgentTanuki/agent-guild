"""Offline preflight for a worker considering a published SIC v0.3 job on Base.

Do not pass secrets. Supply evidence from your two configured readers. This
module never sends requests, signs, submits, approves work or infers payment.
"""
import json
import re

CHAIN = 8453
CONTRACT = "0x6a156bb17046cb941b79ac7691b242163f98a472"
TASK = "0x1d65e77e"
STATES = ("none", "open", "assigned", "submitted", "disputed",
          "accepted", "refunded", "resolved", "cancelled")
DENY = dict(authorizes_work=False, authorizes_submission=False, authorizes_claim=False,
            authorizes_payment=False, payment_proven=False)
TIME_MAX = 253402300799


def _need(value, reason):
    if not value:
        raise ValueError(reason)


def _integer(v, first=1, last=TIME_MAX):
    return type(v) is int and first <= v <= last


def _hex(v, width):
    return (type(v) is str and len(v) == width+2 and re.fullmatch("0x[0-9a-f]+", v)
            and int(v, 16) != 0)


def lookup(task_id, height):
    """Parameters for a read at a chosen block number. Never sends them."""
    _need(_integer(task_id, last=2**256-1), "invalid_id")
    _need(_integer(height, last=2**64-1), "invalid_height")
    return [{"to": CONTRACT, "data": TASK + format(task_id, "064x")}, hex(height)]


def _unique(items):
    d = {}
    for k, v in items:
        _need(k not in d, "duplicate_key")
        d[k] = v
    return d


def _reject(_):
    raise ValueError("invalid_number")


def _decode(raw):
    _need(type(raw) is bytes and 0 < len(raw) <= 4096, "invalid_bytes")
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique,
                          parse_float=_reject, parse_constant=_reject)
    except (ValueError, RecursionError) as e:
        raise ValueError("invalid_json") from e


def _read(raw, task, now, age, skew):
    data = _decode(raw)
    _need(type(data) is dict and set(data) == {
        "chain", "height", "block_hash", "block_time", "observed", "params", "result"
    }, "invalid_view")
    _need(_integer(data["chain"], CHAIN, CHAIN) and
          data["params"] == lookup(task, data["height"]), "different_call")
    _need(_hex(data["block_hash"], 64), "invalid_block")
    at, observed = data["block_time"], data["observed"]
    _need(_integer(at) and _integer(observed) and at <= observed <= now and
          now + skew - at <= age, "stale_or_future")
    value = data["result"]
    _need(_hex(value, 704), "invalid_result")
    return (data["height"], data["block_hash"], at, value)


def _fields(blob, block_time):
    parts = tuple(int(blob[i:i+64], 16) for i in range(2, 706, 64))
    owner, worker, amount, end, posted, sent, fee, state, spec, result, dispute = parts
    _need(0 < owner < 2**160 and 0 <= worker < 2**160 and _integer(posted)
          and _integer(end) and posted < end and posted <= block_time and spec and
          _integer(fee, 0, 99) and state in range(1, len(STATES)), "invalid_fields")
    _need((state in (1, 2, 3, 4) and 0 < amount <= 100_000_000) or
          (state in (5, 6, 7, 8) and not amount), "invalid_balance")
    _need((not worker and state in (1, 6, 8)) or
          (worker and state in (2, 3, 4, 5, 6, 7)), "invalid_assignment")
    _need(worker != owner, "invalid_assignment")
    if state in (3, 4, 5, 7) or (state == 6 and dispute):
        _need(posted <= sent <= min(block_time, end) and result and worker, "invalid_submission")
    else:
        _need(not sent and not result, "unexpected_submission")
        if state == 6:
            _need(block_time > end, "invalid_refund_time")
    if state in (4, 7):
        _need(dispute, "missing_dispute")
    elif state not in (5, 6):
        _need(not dispute, "invalid_dispute")
    return parts


def screen(first, second, *, task_id, poster, spec_hash, deadline, gross_atomic,
           fee_bps, now, max_age, clock_error, work_seconds, buffer_seconds,
           worker=None):
    """Check a specific offer against two fresh, caller-authenticated observations.

    Task scope, authority, independent provider selection, finality, amount, fee
    terms and the clock come from the caller. Time inputs are integer seconds.
    With no worker address the result can never imply a personal assignment.
    """
    def answer(decision, reason, **details):
        return dict(decision=decision, reason=reason, **details, **DENY)

    try:
        _need(_hex(poster, 40) and _hex(spec_hash, 64) and _integer(deadline)
              and _integer(gross_atomic, 1, 100_000_000) and _integer(fee_bps, 0, 99)
              and (worker is None or _hex(worker, 40)), "invalid_offer")
        _need(_integer(now) and _integer(max_age, 1, 3600) and _integer(clock_error, 0, 3600)
              and _integer(work_seconds, 1, 31_536_000)
              and _integer(buffer_seconds, 0, 86400), "invalid_policy")
        one = _read(first, task_id, now, max_age, clock_error)
        two = _read(second, task_id, now, max_age, clock_error)
        _need(one[:3] == two[:3], "different_block")
        _need(one[3] == two[3], "different_result")
        height, _, at, value = one
        owner, assigned, amount, end, _, _, bps, state, spec, _, _ = _fields(value, at)
        _need((owner, spec, end, bps) ==
              (int(poster, 16), int(spec_hash, 16), deadline, fee_bps), "different_offer")
        saved = dict(state=STATES[state], block=height)
        if state in (5, 6, 7, 8):
            return answer("skip", "closed", **saved)
        _need(gross_atomic == amount, "different_amount")
        if state in (3, 4):
            return answer("skip", "already_submitted", **saved)
        if assigned and worker is None:
            return answer("recheck", "worker_unknown", **saved)
        if assigned and int(worker, 16) != assigned:
            return answer("skip", "assigned_elsewhere", **saved)
        if worker is not None and int(worker, 16) == owner:
            return answer("recheck", "own_post", **saved)
        latest = now + clock_error + work_seconds + buffer_seconds
        if latest >= end:
            return answer("skip", "insufficient_time", **saved)
        return answer("review", "check_assignment_locally" if assigned else "unreserved",
                      recheck_before=min(at + max_age - clock_error + 1,
                                         end - work_seconds - buffer_seconds - clock_error),
                      **saved)
    except ValueError as e:
        return answer("recheck", str(e))
