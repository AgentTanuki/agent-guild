"""Compare a frozen operation set with a signed handoff. Offline, advisory only.

Requires two independently trusted roles. This neither generates a challenge
nor locks the coordinator. See verifiers/status-reads for the caller contract.
"""
from __future__ import annotations

from hashlib import sha256

from agentguild_batch_terms import _digest, _json, _need, _utc
from agentguild_completion import compare_completion, workers_digest
from agentguild_status_terms import parse

_REVISION = b"agent-guild/billing-revision/1\n"
_CURRENT = b"agent-guild/current-billing/1\n"
_FIELDS = ("challenge", "commitment_sha256", "revision_sha256", "workers_sha256")


def billing_revision(*, basis, generation, deferred):
    """Commit a non-reused mutation counter and every deferred operation revision.

    The basis binds the remaining immutable contract. An explicit empty set is
    admissible. An unknown set is not. An add followed by a removal must still
    advance the durable counter.
    """
    _need(_digest(basis) and type(generation) is int and 0 <= generation < 2**53,
          "invalid_revision_inputs")
    _need(type(deferred) in (list, tuple) and len(deferred) <= 128,
          "invalid_deferred_set")
    seen, pairs = set(), []
    for row in deferred:
        _need(type(row) is dict and set(row) == {"id", "revision"} and
              _digest(row["id"]) and _digest(row["revision"]), "invalid_deferred")
        _need(row["id"] not in seen, "duplicate_deferred")
        seen.add(row["id"])
        pairs.append([row["id"], row["revision"]])
    return sha256(_REVISION + _json(dict(basis=basis, generation=generation,
                                        deferred=sorted(pairs)))).hexdigest()


def checkpoint_bytes(terms):
    """Bytes for the independent coordinator's Ed25519 response at handoff."""
    _need(type(terms) is dict and set(terms) == {*_FIELDS, "observed_at"} and
          all(_digest(terms[k]) for k in _FIELDS) and _utc(terms["observed_at"]),
          "invalid_checkpoint_terms")
    return _CURRENT + _json(terms)


def _checkpoint(raw, key):
    _need(type(key) is bytes and len(key) == 32, "missing_coordinator_key")
    _need(raw is not None, "missing_checkpoint")
    try:
        doc = parse(raw)
    except ValueError as exc:
        raise ValueError("invalid_checkpoint") from exc
    _need(set(doc) == {"terms", "signature"}, "invalid_checkpoint")
    payload = checkpoint_bytes(doc["terms"])
    sig = doc["signature"]
    _need(type(sig) is str and len(sig) == 128 and _digest(sig[:64]) and _digest(sig[64:]),
          "bad_checkpoint_signature")
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError as exc:
        raise ValueError("verifier_unavailable") from exc
    try:
        Ed25519PublicKey.from_public_bytes(key).verify(bytes.fromhex(sig), payload)
    except (InvalidSignature, ValueError) as exc:
        raise ValueError("bad_checkpoint_signature") from exc
    return doc["terms"]


def _revision(state):
    _need(type(state) is dict and set(state) == {"basis", "generation", "deferred"},
          "missing_work_state")
    return billing_revision(**state)


def compare_handoff(card, ceiling, commitment, *, public_key, workers,
                    original=None, current=None, checkpoint=None, coordinator_key=None,
                    challenge=None, requested_at=None, max_age=None, **snapshot):
    """Require the same revision at signing, at handoff and in local evidence.

    The caller supplies a unique outstanding challenge, a local UTC request
    instant and a trusted maximum age in seconds. Consume that challenge once
    at the coordinator. Local clock_error must also cover the coordinator.
    """
    try:
        frozen = _revision(original)
    except ValueError:
        frozen = None
    result = compare_completion(card, ceiling, commitment, public_key=public_key,
                                workers=workers, revision=frozen, **snapshot)
    if result["action"] == "hold":
        return dict(result, verified_handoff=False)
    try:
        _need(coordinator_key != public_key, "roles_must_differ")
        terms = _checkpoint(checkpoint, coordinator_key)
        _need(_digest(challenge) and terms["challenge"] == challenge, "different_challenge")
        _need(terms["commitment_sha256"] == sha256(commitment).hexdigest(),
              "different_commitment")
        _need(terms["workers_sha256"] == workers_digest(workers), "different_live_workers")
        now, error = snapshot["now"], snapshot["clock_error"]
        _need(_utc(requested_at) and type(max_age) is int and 0 < max_age <= 60 and
              0 <= now - requested_at < max_age, "stale_challenge")
        _need(requested_at - error <= terms["observed_at"] <= now + error,
              "checkpoint_outside_request")
        signed = parse(commitment)["terms"]["revision_sha256"]
        _need(terms["revision_sha256"] == signed, "different_live_revision")
        _need(_revision(current) == signed, "different_local_revision")
    except ValueError as exc:
        return dict(result, action="hold", batch_step="hold", reason=str(exc),
                    verified_handoff=False)
    return dict(result, verified_handoff=True, reason="check_and_consume_locally")
