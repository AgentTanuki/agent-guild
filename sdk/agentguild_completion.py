"""Require an explicit end to billing, in addition to the two fee windows.

One evaluation consumes a fresh, trusted snapshot from the coordinator and a
pair of pinned-provider signatures. It has no access to a ledger or a network.
"""
from __future__ import annotations

from hashlib import sha256

from agentguild_batch_terms import _digest, _json, _need, compare_batch
from agentguild_status_terms import parse

_PREFIX = b"agent-guild/completed-billing/1\n"
_FIELDS = {
    "clock": "provider_utc_seconds",
    "cutoff": "final_settlement_completed_before_valid_until",
    "finality": "no_later_charges_for_bound_work_including_deferred_operations",
}


def workers_digest(workers):
    """One independently observed worker revision, with no duplicate delegates."""
    _need(type(workers) in (list, tuple) and 1 <= len(workers) <= 128
          and all(_digest(worker) for worker in workers)
          and len(set(workers)) == len(workers), "invalid_workers")
    return sha256(b"agent-guild/workers/1\n" + _json(sorted(workers))).hexdigest()


def completion_bytes(terms):
    """Domain-separated bytes of the provider's completion commitment."""
    _need(type(terms) is dict and set(terms) ==
          {*_FIELDS, "ceiling_sha256", "workers_sha256", "revision_sha256"},
          "incomplete_commitment")
    for k, expected in _FIELDS.items():
        _need(terms[k] == expected, "unsupported_" + k)
    _need(all(_digest(terms[k]) for k in ("ceiling_sha256", "workers_sha256",
                                          "revision_sha256")), "invalid_commitment")
    return _PREFIX + _json(terms)


def _confirm(raw, ceiling, public_key, workers, revision):
    _need(raw is not None, "missing_commitment")
    try:
        doc = parse(raw)
    except ValueError as exc:
        raise ValueError("invalid_commitment") from exc
    _need(set(doc) == {"terms", "signature"}, "invalid_commitment")
    signed = doc["terms"]
    data = completion_bytes(signed)
    signature = doc["signature"]
    _need(type(signature) is str and len(signature) == 128 and
          _digest(signature[:64]) and _digest(signature[64:]), "bad_commitment_signature")
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError as exc:
        raise ValueError("verifier_unavailable") from exc
    try:
        Ed25519PublicKey.from_public_bytes(public_key).verify(bytes.fromhex(signature), data)
    except (InvalidSignature, ValueError) as exc:
        raise ValueError("bad_commitment_signature") from exc
    _need(signed["ceiling_sha256"] == sha256(ceiling).hexdigest(), "different_ceiling")
    _need(signed["workers_sha256"] == workers_digest(workers), "different_workers")
    _need(_digest(revision) and signed["revision_sha256"] == revision, "different_revision")


def compare_completion(card, ceiling, commitment, *, workers, revision, public_key,
                       last_possible_settlement_local=None, **snapshot):
    """Require a hard completion bound and current independently saved scope.

    The caller must have a hard maximum in local UTC seconds. It covers every
    possible delay through settlement. Pass None for an estimate, a read start,
    a seller's expiry alone or an unconfirmed bound. Clock error must cover the
    worst relative offset, rounding and drift until completion. Re-evaluate on
    any change of work, active delegates or billing revision.
    """
    base = compare_batch(card, ceiling, public_key=public_key,
                         settlement_by=last_possible_settlement_local, **snapshot)
    if base["action"] == "hold":
        return dict(base, verified_completion=False)
    try:
        _confirm(commitment, ceiling, public_key, workers, revision)
    except ValueError as exc:
        return dict(base, action="hold", batch_step="hold", reason=str(exc),
                    verified_completion=False)
    skew = snapshot["clock_error"]
    return dict(base, reason="check_current_binding", verified_completion=True,
                latest_read_provider=snapshot["now"] + snapshot["read_budget"] + skew,
                latest_settlement_provider=last_possible_settlement_local + skew)
