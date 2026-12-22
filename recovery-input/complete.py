"""Expand an AG 2.21 redacted recovery request offline. Python 3.10+."""
import json
import sys


_FIELDS = {
    "purchase": int, "terms": int, "authorization": int,
    "settlement": ("unknown", "pending", "consumed", "confirmed", "unused_after_expiry"),
    "delivered": bool,
    "response_state": ("unspecified", "no_http_status", "accepted_pending", "request_error",
                       "server_error", "empty_body"),
    "job_lookup": ("unspecified", "task_id", "client_key", "unavailable", "inconclusive",
                   "conflict"),
    "status_fee": ("unspecified", "unknown", "may_charge", "verified_free"),
    "refund_state": ("unspecified", "reported", "wallet_pending", "account_credit",
                     "unused_balance", "wallet_transfer"),
    "transfer": int, "original_retained": bool, "seller_replay_verified": bool,
}
_DEFAULT = dict(response_state="unspecified", job_lookup="unspecified", status_fee="unspecified",
                refund_state="unspecified", transfer=None, original_retained=False,
                seller_replay_verified=False)
LIMIT = 65536


def _check(valid):
    if not valid:
        raise ValueError("invalid redacted recovery request")


def _unique(pairs):
    obj = {}
    for key, value in pairs:
        _check(key not in obj)
        obj[key] = value
    return obj


def _reject(value):
    raise ValueError("expected an integer, boolean, category or null")


def _row(observed):
    _check(type(observed) is dict and not observed.keys() - _FIELDS.keys())
    row = {**_DEFAULT, **observed}
    _check(row.keys() == _FIELDS.keys())
    for key, choices in _FIELDS.items():
        value = row[key]
        if choices is bool:
            _check(type(value) is bool)
        elif choices is int:
            if key == "transfer" and value is None:
                continue
            _check(type(value) is int and 1 <= value <= 32)
        else:
            _check(type(value) is str and value in choices)
    # Contradictory evidence belongs in the reconciliation response. Do not
    # repair or silently discard a transfer, change an enum or invent an ID.
    return {key:row[key] for key in _FIELDS}


def complete(raw):
    """Only fill defaults defined by the 2.21 server. Never produce payment authority."""
    _check(type(raw) is bytes and 0 < len(raw) <= LIMIT)
    try:
        v = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique,
                       parse_float=_reject, parse_constant=_reject)
        _check(type(v) is dict and not v.keys() - {"attempts", "recipient_requires_provenance"})
        rows = v.get("attempts")
        _check(type(rows) is list and 1 <= len(rows) <= 32)
        needs = v.get("recipient_requires_provenance", False)
        _check(type(needs) is bool)
        return dict(attempts=[_row(x) for x in rows], recipient_requires_provenance=needs)
    except (ValueError, OverflowError, RecursionError):
        raise ValueError("invalid redacted recovery request") from None


def for_worker(raw):
    """Treat an omitted price as unknown, even with an existing task ID."""
    result = complete(raw)
    for row in result["attempts"]:
        if row["status_fee"] == "unspecified":
            row["status_fee"] = "unknown"
    return result


if __name__ == "__main__":
    try:
        _check(len(sys.argv) == 1)
        print(json.dumps(for_worker(sys.stdin.buffer.read(LIMIT + 1)), separators=(",", ":")))
    except ValueError:
        sys.stderr.write('{"error":"invalid_redacted_request"}\n')
        raise SystemExit(2)
