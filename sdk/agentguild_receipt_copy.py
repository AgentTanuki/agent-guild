"""Compare a typed work submission to an independently retained Base USDC event.

Python 3.9+, standard library. No network or wallet. A match is a copy check:
it cannot establish finality, ownership, eligibility or payment for a job.
See verifiers/receipt-copy/README.md for the trust assumptions.
"""
import json
import re
import sys


NETWORK = "eip155:8453"
ASSET = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"
EVENT = ("network", "asset", "transaction", "log_index", "payer", "pay_to", "amount_atomic")
FIELDS = ("assignment_sha256", *EVENT, "amount_usdc")
MAX_BYTES = 8192
_LIMIT = (1 << 256) - 1


def _hex(value, size):
    if (type(value) is not str or len(value) != size + 2
            or not re.fullmatch("0x[0-9A-Fa-f]+", value) or int(value[2:], 16) == 0):
        raise ValueError("invalid hex")
    return value.lower()


def _atomic(value):
    if (type(value) is not str or len(value) > 78 or not re.fullmatch(r"[1-9][0-9]*", value)
            or int(value) > _LIMIT):
        raise ValueError("invalid atomic units")
    return value


def _format(units):
    whole, fraction = divmod(units, 1_000_000)
    return f"{whole}.{fraction:06d}"


def _field(name, value):
    if name in ("asset", "payer", "pay_to", "transaction"):
        return _hex(value, 64 if name == "transaction" else 40)
    if name == "log_index":
        if type(value) is not int or not 0 <= value < 2**64:
            raise ValueError("invalid block log index")
    elif name == "network":
        if type(value) is not str or not re.fullmatch(r"eip155:[1-9][0-9]{0,19}", value):
            raise ValueError("invalid network")
    elif name == "assignment_sha256":
        if (type(value) is not str or not re.fullmatch("[0-9a-f]{64}", value)
                or value == "0" * 64):
            raise ValueError("invalid assignment digest")
    elif name == "amount_atomic":
        return _atomic(value)
    elif name == "amount_usdc":
        if (type(value) is not str or len(value) > 79
                or not re.fullmatch(r"(?:0|[1-9][0-9]*)(?:\.[0-9]{1,6})?", value)):
            raise ValueError("invalid decimal amount")
        whole, _, fraction = value.partition(".")
        units = int(whole) * 1_000_000 + int(fraction.ljust(6, "0"))
        if not 1 <= units <= _LIMIT:
            raise ValueError("amount outside range")
        return _format(units)
    else:
        raise ValueError("unknown field")
    return value


def make_copy(assignment_sha256, event):
    """Build one local row, using a trusted assignment digest and its verified event.

    The seven event fields match the AG seller checker. The assignment digest must
    come from the original agreement, independent of the submitted text. Never
    generate the reference by looking for nearby transactions. The returned row
    includes public addresses. Keep it local unless sharing is authorised.
    """
    if type(event) is not dict or set(event) != set(EVENT):
        raise ValueError("expected exactly one seven-field event")
    row = {k: _field(k, event[k]) for k in EVENT}
    if row["network"] != NETWORK or row["asset"] != ASSET or row["payer"] == row["pay_to"]:
        raise ValueError("expected an external Base USDC transfer")
    return {"assignment_sha256": _field("assignment_sha256", assignment_sha256),
            **row, "amount_usdc": _format(int(row["amount_atomic"]))}


def _result(status, *, missing=(), changed=(), invalid=()):
    return {
        "schema": "agent-guild/receipt-copy/v1", "status": status,
        "missing_fields": list(missing), "different_fields": list(changed),
        "invalid_fields": list(invalid), "observation_only": True,
        "verified_chain": False, "verified_job_binding": False,
        "authorizes_submission": False, "authorizes_payment": False,
        "authorizes_replay": False,
    }


def check_copy(assignment_sha256, event, submitted):
    """Report mismatches without echoing values or recommending a replacement.

    A row with missing fields can show a conflict but can never yield a match.
    The decimal amount refers to the Transfer log, never the vendor's service fee.
    """
    try:
        expected = make_copy(assignment_sha256, event)
    except ValueError:
        return _result("invalid_reference")
    if type(submitted) is not dict or set(submitted) - set(FIELDS):
        return _result("invalid_submission")
    missing, changed, invalid = [], [], []
    for key in FIELDS:
        if key not in submitted:
            missing.append(key)
            continue
        try:
            if _field(key, submitted[key]) != expected[key]:
                changed.append(key)
        except ValueError:
            invalid.append(key)
    if invalid:
        status = "invalid_submission"
    elif changed:
        status = "conflict"
    elif missing:
        status = "incomplete"
    else:
        status = "same_copy"
    return _result(status, missing=missing, changed=changed, invalid=invalid)


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON member")
    return result


def _reject(_):
    raise ValueError("use decimal strings and integer indices")


def compare_json(data):
    """One bounded JSON object. Invalid inputs never echo rejected data."""
    try:
        if type(data) is not bytes or len(data) > MAX_BYTES:
            return _result("invalid_input")
        packet = json.loads(data.decode("utf-8"), object_pairs_hook=_unique,
                            parse_constant=_reject, parse_float=_reject)
        if type(packet) is not dict or set(packet) != {"assignment_sha256", "event", "submitted"}:
            return _result("invalid_input")
        return check_copy(packet["assignment_sha256"], packet["event"], packet["submitted"])
    except (ValueError, RecursionError):
        return _result("invalid_input")


if __name__ == "__main__":
    if sys.argv[1:]:
        raise SystemExit(2)
    result = compare_json(sys.stdin.buffer.read(MAX_BYTES + 1))
    print(json.dumps(result, separators=(",", ":")))
    raise SystemExit(0 if result["status"] == "same_copy" else 1)
