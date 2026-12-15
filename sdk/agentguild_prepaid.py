"""Audit a pair of seller-reported debits for one immutable terminal status.

Offline, synthetic research profile. No I/O, permission to charge, lookup,
replay, live billing integration or evidence of product delivery. The caller
must pin the signer, job binding, ledger, policy, balance and both request IDs.
Requires the companion status terms parser and cryptography 42+.
"""
from hashlib import sha256
import json
import re

from agentguild_status_terms import parse


class _Hold(ValueError):
    pass


def _need(test):
    if not test:
        raise _Hold("inconsistent evidence")


def _shape(v, names):
    _need(type(v) is dict and set(v) == set(names.split()))


def _int(v):
    _need(type(v) is int and 0 <= v < 2**53)
    return v


def _hex(v):
    _need(type(v) is str and re.fullmatch("[0-9a-f]{64}", v))
    return v


def _fee(fee):
    _shape(fee, "unit credits_per_read terminal_repeat after_expiry other_charges")
    _need(fee["unit"] == "prepaid_credit" and _int(fee["credits_per_read"]) > 0)
    _need(fee["terminal_repeat"] in ("free_same_revision", "charged_each_read"))
    _need(fee["after_expiry"] == "unavailable" and fee["other_charges"] == "none")


def screen(card):
    """A hint only. An omitted field is unknown, and an idempotent read can debit again."""
    out = dict(status_fee="unknown", status_idempotent="unknown", action="hold",
               authorizes_read=False, authorizes_payment=False, authorizes_replay=False)
    if type(card) is not dict:
        return out
    flag = card.get("status_idempotent")
    if type(flag) is bool:
        out["status_idempotent"] = flag
    value = card.get("status_fee")
    try:
        _fee(value)
    except _Hold:
        return out
    out["status_fee"] = "prepaid_credit"
    if flag is True and set(card) == {"status_idempotent", "status_fee"}:
        out["action"] = "verify_debit_terms_locally"
    return out


def compare_status_price(raw, *, now, clock_error, read_budget, session_until,
                         trusted_until, meter="unknown"):
    """Summarize a proposed two-field catalogue entry without authorizing traffic.

    The worker supplies integer UTC seconds and a bound on the read duration.
    This strict example is for session-scoped GET by operation_id only. A
    matching hint still needs independently bound terms and a local decision.
    Never spend to obtain an observation of the meter.
    """
    out = dict(action="hold", status_fee="unknown", status_idempotent="unknown",
               reason="invalid_card", authorizes_read=False, authorizes_payment=False,
               authorizes_replay=False, delivery_proven=False)
    try:
        card = parse(raw)
    except ValueError:
        return out
    if not set(card) <= {"status_idempotent", "status_fee"}:
        return out
    flag = card.get("status_idempotent")
    if type(flag) is bool:
        out["status_idempotent"] = flag
    if "status_fee" not in card:
        return dict(out, reason="absent_fee")
    fee = card["status_fee"]
    if fee == "unknown":
        return dict(out, reason="explicit_unknown")
    if screen(card)["status_fee"] == "prepaid_credit":
        return dict(out, status_fee="prepaid_credit", reason="metered")
    fixed = dict(amount="0", unit="per_call", billing="none", source="provider_terms",
                 scope="same_session", method="GET", key="operation_id")
    if (type(fee) is not dict or set(fee) != set(fixed) | {"observed_at", "valid_until"}
            or any(fee[k] != v for k, v in fixed.items())):
        return dict(out, reason="unrecognized_or_conflicting_terms")
    start, end = fee["observed_at"], fee["valid_until"]
    if (any(type(x) is not int or not 0 < x <= 253402300799
            for x in (start, end, now, read_budget, session_until, trusted_until))
            or type(clock_error) is not int or not 0 <= clock_error <= 253402300799
            or start >= end):
        return dict(out, reason="invalid_window")
    out["status_fee"] = "advertised_zero"
    if flag is not True:
        return dict(out, reason="idempotence_unconfirmed")
    bound = min(end, session_until, trusted_until)
    if now - clock_error < start or now + clock_error + read_budget >= bound:
        return dict(out, reason="outside_window")
    if type(meter) is not str or meter != "unchanged":
        return dict(out, reason="meter_changed" if type(meter) is str and meter == "changed"
                    else "meter_unknown")
    return dict(out, action="verify_binding_locally", reason="candidate",
                must_finish_before=bound)


def _domain(kind, fields):
    _need(kind in ("policy", "receipt"))
    raw = json.dumps(fields, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")
    return b"agent-guild/prepaid-status/1/" + kind.encode("ascii") + b"\n" + raw


def _envelope(kind, obj, key):
    _shape(obj, "fields signature")
    sig = obj["signature"]
    _need(type(sig) is str and re.fullmatch("[0-9a-f]{128}", sig))
    fields = obj["fields"]
    raw = _domain(kind, fields)
    key.verify(bytes.fromhex(sig), raw)
    return fields, sha256(raw).hexdigest()


def audit(raw, *, public_key, binding_sha256, ledger_sha256, policy_sha256,
          starting_balance, prior_sequence, reads, terminal_bytes):
    """Check two already received records. Values must come from independent local records.

    reads is a pair of (distinct request digest, authorised cap in credit units).
    Input raw is the exact UTF-8 JSON bytes of a policy and two signed receipts.
    This deliberately narrow profile permits no concurrent ledger changes, other
    charges, partial debits, refunds or inferred first receipt after a timeout.
    """
    base = dict(authorizes_read=False, authorizes_payment=False, authorizes_replay=False,
                verifies_actual_balance=False, delivery_proven=False)
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError:
        return dict(state="hold", **base)
    try:
        _need(type(public_key) is bytes and len(public_key) == 32)
        key = Ed25519PublicKey.from_public_bytes(public_key)
        doc = parse(raw)
        _shape(doc, "policy receipts")
        p, digest = _envelope("policy", doc["policy"], key)
        _shape(p, "v method key access binding_sha256 ledger_sha256 status_fee status_idempotent "
                  "terminal_immutable starts_at expires_at")
        _need(_int(p["v"]) == 1 and p["method"] == "GET" and p["key"] == "client_key"
              and p["access"] == "session" and p["terminal_immutable"] is True
              and p["status_idempotent"] is True)
        _fee(p["status_fee"])
        _need(_hex(policy_sha256) == digest and _hex(binding_sha256) == p["binding_sha256"]
              and _hex(ledger_sha256) == p["ledger_sha256"])
        _need(0 < _int(p["starts_at"]) < _int(p["expires_at"]) <= 253402300799)
        _need(type(terminal_bytes) is bytes and 0 < len(terminal_bytes) <= 1_048_576)
        terminal = sha256(terminal_bytes).hexdigest()
        _need(type(reads) in (list, tuple) and len(reads) == 2)
        for row in reads:
            _need(type(row) in (list, tuple) and len(row) == 2)
            _hex(row[0])
            _int(row[1])
        _need(reads[0][0] != reads[1][0])
        receipts = doc["receipts"]
        _need(type(receipts) is list and len(receipts) == 2)
        balance = _int(starting_balance)
        seq = _int(prior_sequence)
        t = p["starts_at"]
        ordinary = p["status_fee"]["credits_per_read"]
        same_is_free = p["status_fee"]["terminal_repeat"] == "free_same_revision"
        debits = []
        for i, (record, (read_id, cap)) in enumerate(zip(receipts, reads, strict=True)):
            x, _ = _envelope("receipt", record, key)
            _shape(x, "policy_sha256 read_sha256 state terminal_sha256 sequence at cap_credits "
                      "credits_debited balance_before balance_after")
            _need(x["policy_sha256"] == digest and x["read_sha256"] == read_id and
                  x["state"] == "terminal" and x["terminal_sha256"] == terminal)
            _need(t <= _int(x["at"]) < p["expires_at"] and _int(x["sequence"]) == seq + 1)
            debit = 0 if i and same_is_free else ordinary
            _need(_int(x["cap_credits"]) == cap and _int(x["credits_debited"]) == debit <= cap
                  and _int(x["balance_before"]) == balance and _int(x["balance_after"]) == balance - debit)
            debits.append(debit)
            t, seq, balance = x["at"], x["sequence"], x["balance_after"]
        return dict(state="consistent_receipts", unit="prepaid_credit",
                    credits_debited=debits, balance_before=starting_balance, balance_after=balance,
                    terminal_repeat=p["status_fee"]["terminal_repeat"], **base)
    except (ValueError, TypeError, KeyError, RecursionError, InvalidSignature):
        return dict(state="hold", **base)
