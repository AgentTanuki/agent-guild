"""Offline checks for a zero-cost status action and its later batch bill.

Two decisions always remain local. No call here can reserve a budget, execute
a read, approve spending, obtain payment information or establish delivery.
"""
from __future__ import annotations

from hashlib import sha256
import json
import re

from agentguild_prepaid import compare_status_price
from agentguild_status_terms import ASSET, parse

_HASH = re.compile(r"[0-9a-f]{64}")
_ATOMIC = re.compile(r"0|[1-9][0-9]{0,17}")
_TIME_MAX = 253402300799
_SIGN = b"agent-guild/batch-ceiling/1\n"
_BIND = b"agent-guild/batch-context/1\n"
_COVER = "all_additional_charges_across_workers_through_final_settlement"
_LIMITS = dict(authorizes_read=False, authorizes_payment=False, authorizes_replay=False,
               delivery_proven=False, budget_reserved=False)


def _need(ok, reason):
    if not ok:
        raise ValueError(reason)


def _digest(v):
    return type(v) is str and bool(_HASH.fullmatch(v))


def _price(v):
    _need(type(v) is str and _ATOMIC.fullmatch(v), "invalid_atomic_amount")
    return int(v)


def _utc(v):
    return type(v) is int and 0 < v <= _TIME_MAX


def _json(d):
    return json.dumps(d, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")


def _members(rows):
    _need(type(rows) in (tuple, list) and 1 <= len(rows) <= 128, "invalid_member_set")
    ids, bindings, copy = set(), set(), []
    for row in rows:
        _need(type(row) is dict and set(row) == {"order", "status_binding", "quoted_atomic"},
              "invalid_member")
        ident, target, value = row["order"], row["status_binding"], row["quoted_atomic"]
        _need(_digest(ident) and _digest(target) and _price(value) > 0, "invalid_member")
        _need(ident not in ids and target not in bindings, "duplicate_member")
        ids.add(ident)
        bindings.add(target)
        copy.append(dict(order=ident, status_binding=target, quoted_atomic=value))
    return sorted(copy, key=lambda item: item["order"])


def quote_budget(rows, *, gross_limit_atomic, other_reserved_atomic, additional_max_atomic):
    """Compare all original quotes plus explicit reserves to a gross Base USDC limit.

    Use a separate trusted limit and reservations for the same interval. Include
    every outstanding charge exactly once. Never net expected or later refunds.
    This is arithmetic on already validated quotes, with no check on freshness.
    """
    try:
        saved = _members(rows)
        gross = sum(int(x["quoted_atomic"]) for x in saved)
        total = gross + _price(other_reserved_atomic) + _price(additional_max_atomic)
        limit = _price(gross_limit_atomic)
    except ValueError as error:
        return dict(action="hold", reason=str(error), **_LIMITS)
    return dict(action="verify_reservations_locally" if total <= limit else "hold",
                reason="within_limit" if total <= limit else "over_limit",
                count=len(saved), original_atomic=str(gross), required_atomic=str(total),
                headroom_atomic=str(max(0, limit - total)),
                shortfall_atomic=str(max(0, total - limit)), asset=ASSET, **_LIMITS)


def binding(*, seller, principal, batch, rows):
    """Hash the entire accepted quote set. All identifiers are local SHA-256 values."""
    _need(all(_digest(v) for v in (seller, principal, batch)), "missing_context")
    obj = dict(seller=seller, principal=principal, batch=batch, asset=ASSET, members=_members(rows))
    return sha256(_BIND + _json(obj)).hexdigest()


def signing_bytes(terms, binding_sha256):
    """Canonical bytes for a cooperating provider. This helper holds no private key."""
    _need(_digest(binding_sha256), "invalid_binding")
    _need(type(terms) is dict and set(terms) == {
        "v", "asset", "fee_scope", "fee_ceiling", "coverage", "source", "observed_at", "valid_until"
    }, "invalid_terms")
    _need(type(terms["v"]) is int and terms["v"] == 1 and terms["source"] == "provider_terms"
          and terms["asset"] == ASSET and terms["coverage"] == _COVER, "unsupported_terms")
    _need(terms["fee_scope"] in ("operation", "batch"), "invalid_scope")
    cap = terms["fee_ceiling"]
    _need(type(cap) is dict and set(cap) == {"unit", "amount"} and cap["unit"] == "USDC",
          "unsupported_unit")
    _price(cap["amount"])
    _need(_utc(terms["observed_at"]) and _utc(terms["valid_until"])
          and terms["observed_at"] < terms["valid_until"], "invalid_window")
    return _SIGN + _json(dict(terms=terms, binding_sha256=binding_sha256))


def _verify(raw, digest, public_key):
    _need(type(public_key) is bytes and len(public_key) == 32, "missing_pinned_key")
    try:
        doc = parse(raw)
    except ValueError as exc:
        raise ValueError("invalid_document") from exc
    _need(set(doc) == {"terms", "binding_sha256", "signature"}, "invalid_document")
    _need(doc["binding_sha256"] == digest, "different_batch")
    sig = doc["signature"]
    _need(type(sig) is str and re.fullmatch("[a-f0-9]{128}", sig), "bad_signature")
    data = signing_bytes(doc["terms"], digest)
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError as exc:
        raise ValueError("verifier_unavailable") from exc
    try:
        Ed25519PublicKey.from_public_bytes(public_key).verify(bytes.fromhex(sig), data)
    except (InvalidSignature, ValueError) as exc:
        raise ValueError("bad_signature") from exc
    return doc["terms"]


def compare_batch(card, ceiling, *, seller, principal, batch, rows, order, status_binding,
                  public_key, now, clock_error, read_budget, session_until, trusted_until,
                  settlement_by, ceiling_trusted_until, meter="unknown"):
    """Check a catalogue hint, then the signed ceiling for this entire batch.

    Supply a pinned key, authenticated final settlement bound and separate
    attribute lifetimes from local evidence. All times are integer UTC seconds.
    Unknown settlement or missing limits must hold. The caller still has to
    check the seller's private status terms and effective revision for this job.
    """
    op = compare_status_price(card, now=now, clock_error=clock_error, read_budget=read_budget,
                              session_until=session_until, trusted_until=trusted_until, meter=meter)
    result = dict(action="hold", status_step=op["action"], status_reason=op["reason"],
                  batch_step="hold", verified_batch_signature=False, **_LIMITS)
    if op["action"] != "verify_binding_locally":
        return dict(result, reason="status_held")
    if ceiling is None:
        return dict(result, reason="missing_batch_ceiling")
    try:
        snapshot = _members(rows)
        digest = binding(seller=seller, principal=principal, batch=batch, rows=snapshot)
        _need(_digest(order) and _digest(status_binding) and any(
            x["order"] == order and x["status_binding"] == status_binding for x in snapshot
        ), "different_operation")
        policy = _verify(ceiling, digest, public_key)
        result["verified_batch_signature"] = True
        _need(policy["fee_scope"] == "batch", "operation_only")
        _need(policy["fee_ceiling"]["amount"] == "0", "nonzero_ceiling")
        _need(_utc(settlement_by) and _utc(ceiling_trusted_until), "missing_settlement_bound")
        limit = min(ceiling_trusted_until, policy["valid_until"])
        _need(now - clock_error >= policy["observed_at"], "ceiling_not_yet_valid")
        _need(settlement_by >= now + read_budget, "settlement_before_read_deadline")
        _need(settlement_by + clock_error < limit, "outside_batch_window")
    except ValueError as exc:
        return dict(result, reason=str(exc))
    result.update(action="verify_binding_locally", batch_step="verify_binding_locally",
                  reason="zero_ceiling_candidate", read_must_finish_before=op["must_finish_before"],
                  batch_must_finish_before=limit)
    return result
