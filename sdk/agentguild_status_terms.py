"""Check the advertised price boundary for a saved status link, entirely offline.

catalogue() needs only the Python 3.10+ standard library. verify() additionally
needs cryptography. Neither function performs I/O, handles wallets, approves a
URL, makes a reservation or authorizes a request. This is an AG experiment.
"""
from __future__ import annotations

from hashlib import sha256
import json
import re

ASSET = "eip155:8453/erc20:0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"
FIELDS = ("v", "method", "key", "access", "idempotent", "terminal_immutable",
          "asset", "fee_atomic", "starts_at", "expires_at", "first_after_expiry_atomic")
_CONTEXT = ("seller", "principal", "order", "status_id", "target", "quote_digest")
_SIGN = b"agent-guild/status-read/1\n"
_BIND = b"agent-guild/status-binding/1\n"
_TIME_MAX = 253402300799
_HEX = re.compile("[0-9a-f]{64}")
_AMOUNT = re.compile("0|[1-9][0-9]{0,17}")


def _positive(n):
    return type(n) is int and 0 < n <= _TIME_MAX


def _money(value):
    return type(value) is str and _AMOUNT.fullmatch(value) is not None


def _unique(items):
    obj = dict(items)
    if len(obj) != len(items):
        raise ValueError("duplicate key")
    return obj


def _invalid(_):
    raise ValueError("non-integer number")


def _parse(raw, float_parser):
    if type(raw) is not bytes or not 0 < len(raw) <= 8192:
        raise ValueError("expected 1 to 8192 bytes")
    try:
        obj = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique,
                         parse_constant=_invalid, parse_float=float_parser)
    except (ValueError, RecursionError) as error:
        raise ValueError("invalid JSON object") from error
    if type(obj) is not dict:
        raise ValueError("expected object")
    return obj


def parse(raw):
    """Read a signed object without duplicate keys or numeric coercion."""
    return _parse(raw, _invalid)


def catalogue_bytes(raw):
    """Screen a complete example. Unrelated fractional numbers need no conversion.

    Opaque markers cannot satisfy any status_read field, even if a floating
    literal would round to an allowed integer or zero.
    """
    return catalogue(_parse(raw, lambda _: object()))


def catalogue(example):
    """Check one output example. Missing or malformed fields remain explicit."""
    terms = example.get("status_read") if type(example) is dict else None
    missing_object = type(terms) is not dict
    if missing_object:
        terms = {}
    missing = [k for k in FIELDS if k not in terms]
    invalid = []
    if missing_object:
        invalid.append("status_read")
    if any(k not in FIELDS for k in terms):
        invalid.append("unexpected_field")
    if not missing_object and any(k in example for k in (
            "status_fee", "status_idempotent", "credits_per_read", "balance_after",
            "balance_before", "prepaid_credit", "fee_atomic")):
        invalid.append("ambiguous_status_terms")
    for k in FIELDS:
        if k not in terms:
            continue
        v = terms[k]
        if k == "v":
            ok = type(v) is int and v == 1
        elif k == "method":
            ok = v == "GET"
        elif k == "key":
            ok = v in ("operation_id", "client_key", "settlement_id")
        elif k == "access":
            ok = v in ("public", "session")
        elif k in ("idempotent", "terminal_immutable"):
            ok = type(v) is bool
        elif k == "asset":
            ok = v == ASSET
        elif k in ("starts_at", "expires_at"):
            ok = _positive(v)
        else:
            ok = _money(v) or (k == "first_after_expiry_atomic" and v == "unavailable")
        if not ok:
            invalid.append(k)
    if not missing and not invalid and terms["starts_at"] >= terms["expires_at"]:
        invalid.append("empty_window")
    complete = not (missing or invalid)
    return dict(complete=complete, missing=missing, invalid=invalid,
                advertises_zero=complete and terms["fee_atomic"] == "0",
                job_key=complete and terms["key"] != "settlement_id",
                authorizes_read=False, authorizes_payment=False, authorizes_replay=False)


def binding(*, seller, principal, order, status_id, target, quote_digest):
    """Commit to independently known byte strings. Keep all inputs local.

    Use an opaque, job-specific order value and principal scope, the exact
    request target including query, and the 32 raw bytes of the accepted quote
    hash. Never put a private key, payment authorization or cookie in these fields.
    """
    pieces = (seller, principal, order, status_id, target, quote_digest)
    if not all(type(v) is bytes and 0 < len(v) <= 8192 for v in pieces) or len(quote_digest) != 32:
        raise ValueError("missing or unsupported context")
    h = sha256(_BIND)
    for name, raw in zip(_CONTEXT, pieces, strict=True):
        h.update(name.encode("ascii") + b"\x00" + len(raw).to_bytes(4, "big") + raw)
    return h.hexdigest()


def signing_bytes(terms, digest):
    """Bytes for an endpoint's own Ed25519 signer. Only the finite ASCII profile is accepted."""
    if (not catalogue({"status_read": terms})["complete"] or
            type(digest) is not str or not _HEX.fullmatch(digest)):
        raise ValueError("incomplete policy or binding")
    fields = {"status_read": terms, "binding_sha256": digest}
    return _SIGN + json.dumps(fields, sort_keys=True, separators=(",", ":")).encode("ascii")


def verify(raw, *, expected_binding, public_key, now, clock_error, read_budget,
           trusted_until, access, key, session_until=None):
    """Evaluate a private response under independently pinned identity and local limits.

    UTC seconds. The entire possible read must fit, including clock error and
    transport deadline. No lookup, quote refresh or automatic fallback on refusal.
    An affirmative result only verifies the seller's signed claim and its scope.
    """
    def result(reason, until=None):
        return dict(reason=reason, signed_zero_price=reason == "signed_zero_price",
                    must_finish_before=until, authorizes_read=False, authorizes_payment=False,
                    authorizes_replay=False, delivery_proven=False)

    try:
        doc = parse(raw)
    except ValueError:
        return result("invalid_json")
    if set(doc) != {"status_read", "binding_sha256", "signature"} or not catalogue(doc)["complete"]:
        return result("incomplete_terms")
    if (type(expected_binding) is not str or not _HEX.fullmatch(expected_binding) or
            doc["binding_sha256"] != expected_binding):
        return result("different_binding")
    terms = doc["status_read"]
    if type(public_key) is not bytes or len(public_key) != 32:
        return result("missing_pinned_key")
    if type(doc["signature"]) is not str or not re.fullmatch("[0-9a-f]{128}", doc["signature"]):
        return result("bad_signature")
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError:
        return result("verifier_unavailable")
    try:
        Ed25519PublicKey.from_public_bytes(public_key).verify(
            bytes.fromhex(doc["signature"]), signing_bytes(terms, expected_binding))
    except (InvalidSignature, ValueError):
        return result("bad_signature")
    if access != terms["access"] or key != terms["key"]:
        return result("different_scope")
    if key == "settlement_id":
        return result("settlement_only")
    if not terms["idempotent"]:
        return result("non_idempotent")
    if terms["fee_atomic"] != "0":
        return result("priced_read")
    if (not all(_positive(x) for x in (now, read_budget, trusted_until)) or
            type(clock_error) is not int or not 0 <= clock_error <= _TIME_MAX):
        return result("unknown_time_bound")
    if ((access == "session" and not _positive(session_until)) or
            (access == "public" and session_until is not None)):
        return result("unknown_session_scope")
    if now - clock_error < terms["starts_at"]:
        return result("not_yet_valid")
    if now >= terms["expires_at"]:
        return result("expired")
    if now >= trusted_until:
        return result("local_expiry")
    if access == "session" and now >= session_until:
        return result("session_expired")
    stop = min(terms["expires_at"], trusted_until)
    if access == "session":
        stop = min(stop, session_until)
    if now + clock_error + read_budget >= stop:
        return result("insufficient_time")
    return result("signed_zero_price", stop)
