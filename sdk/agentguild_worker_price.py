"""Local continuity check for redacted AG recovery requests. Python 3.10+.

A trusted coordinator pins the request *before* it crosses a worker or tool
boundary. The next worker retrieves the current pin independently. Protect
that store and verify its freshness. A digest by itself authenticates nobody.
The only output of resume() is input to an advisory reconciliation. No I/O,
external actions, tokens, purchases, payments, retries or read permissions.
"""
from hashlib import sha256
import json

_MAX_WIRE = 32768
_TAG = b"agent-guild/worker-price/1\n"
_NEEDED = {"purchase", "terms", "authorization", "settlement", "delivered"}
_FLAGS = {"delivered", "original_retained", "seller_replay_verified"}
_FEES = ("verified_free", "unknown", "may_charge")
_VALUES = {
    "settlement": ("unknown", "pending", "consumed", "confirmed", "unused_after_expiry"),
    "response_state": ("unspecified", "no_http_status", "accepted_pending",
                       "request_error", "server_error", "empty_body"),
    "job_lookup": ("unspecified", "task_id", "client_key", "unavailable",
                   "inconclusive", "conflict"),
    "status_fee": _FEES + ("unspecified",),
    "refund_state": ("unspecified", "reported", "wallet_pending", "account_credit",
                     "unused_balance", "wallet_transfer"),
}
_ALLOWED = _NEEDED | _FLAGS | _VALUES.keys() | {"transfer"}


class Hold(ValueError):
    """Stop the handoff. Never fall back to the unchecked request."""


def _check(ok):
    if not ok:
        raise Hold("unusable or changed recovery context")


def _pairs(pairs):
    data = dict(pairs)
    _check(len(data) == len(pairs))
    return data


def _reject(_):
    raise Hold("unexpected JSON number")


def _number(x, *, floor=1, ceiling=2**53 - 1):
    return type(x) is int and floor <= x <= ceiling


def _read(raw, *, initial):
    _check(type(raw) is bytes and 0 < len(raw) <= _MAX_WIRE)
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs,
                          parse_float=_reject, parse_constant=_reject)
    except (ValueError, RecursionError):
        raise Hold("invalid recovery data") from None
    _check(type(data) is dict and set(data) in (
        {"attempts"}, {"attempts", "recipient_requires_provenance"}))
    _check(type(data.get("recipient_requires_provenance", False)) is bool)
    rows = data["attempts"]
    _check(type(rows) is list and 1 <= len(rows) <= 32)
    for row in rows:
        _check(type(row) is dict and _NEEDED <= row.keys() <= _ALLOWED)
        for k in ("purchase", "terms", "authorization"):
            _check(_number(row[k], ceiling=32))
        _check(row.get("transfer") is None or _number(row["transfer"], ceiling=32))
        for k in _FLAGS.intersection(row):
            _check(type(row[k]) is bool)
        for k in _VALUES.keys() & row.keys():
            _check(type(row[k]) is str and row[k] in _VALUES[k])
        if row.get("status_fee", "unspecified") == "unspecified":
            # Older callers may omit the fee only at the trusted original.
            _check(initial)
            row["status_fee"] = "unknown"
    return data


def _encode(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("ascii")


def _digest(body, context, until):
    _check(type(context) is bytes and 16 <= len(context) <= 4096)
    _check(_number(until))
    return sha256(_TAG + sha256(context).digest() + until.to_bytes(8, "big") + body).digest()


def prepare(original, *, context, valid_until):
    """Return (redacted packet bytes, private 32-byte digest).

    Use a fresh, independently trusted context per order or batch revision.
    Store the digest, exclusive UTC deadline in whole seconds and context in
    trusted local state. Only the packet crosses the untrusted handoff.
    """
    body = _encode(_read(original, initial=True))
    return body, _digest(body, context, valid_until)


def resume(packet, *, expected, context, valid_until, now, clock_error, local_fees=None):
    """Bind the received bytes and apply the current worker's own observations.

    expected, context, valid_until and the clock come from trusted local state.
    now is UTC in whole seconds, clock_error a nonnegative upper bound including
    any rounding. local_fees maps each purchase number to the worker's price
    category for the same route. Use unknown unless checked for every attempt.
    Return only a new, conservative redacted body for guild_x402_reconcile.
    """
    _check(type(expected) is bytes and len(expected) == 32)
    _check(_number(valid_until) and _number(now) and _number(clock_error, floor=0)
           and now + clock_error < valid_until)
    data = _read(packet, initial=False)
    _check(_digest(_encode(data), context, valid_until) == expected)
    rows = data["attempts"]
    purchases = {row["purchase"] for row in rows}
    if local_fees is None:
        local_fees = {}
    _check(type(local_fees) is dict)
    local = local_fees.copy()
    for p, fee in local.items():
        _check(type(p) is int and p in purchases and type(fee) is str and fee in _FEES)
    # Any metered attempt holds the entire purchase. No observation may
    # promote another attempt or purchase to free. The local value is never
    # read from the packet itself.
    rank = {p: _FEES.index(local.get(p, "unknown")) for p in purchases}
    for row in rows:
        p = row["purchase"]
        rank[p] = max(rank[p], _FEES.index(row["status_fee"]))
    for row in rows:
        row["status_fee"] = _FEES[rank[row["purchase"]]]
    return _encode(data)
