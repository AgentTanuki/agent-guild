"""Keep a compact proof of past acceptance outside the response cache.

Local, offline, Python 3.10+. The witness owner authenticates the snapshot
commitment independently. This module never prunes or reopens a job.
"""
from dataclasses import dataclass
from hashlib import sha256
import hmac

from .agentguild_refund_splits import _digest, _pin, _require, _number
from .agentguild_refund_witness import (
    CAPACITY, Register, Request, _entry, _prefixes, _state, _transaction,
)


def _leaf(entry):
    _pin(entry)
    return sha256(b"\x00" + bytes.fromhex(entry)).digest()


def _parent(left, right):
    return sha256(b"\x01" + left + right).digest()


def _split(size):
    # RFC 9162, 2.1. Largest power of two strictly smaller than size.
    return 1 << ((size - 1).bit_length() - 1)


def _root(rows):
    if len(rows) == 1:
        return _leaf(rows[0])
    k = _split(len(rows))
    return _parent(_root(rows[:k]), _root(rows[k:]))


def _siblings(rows, index):
    if len(rows) == 1:
        return ()
    k = _split(len(rows))
    if index < k:
        return _siblings(rows[:k], index) + (_root(rows[k:]).hex(),)
    return _siblings(rows[k:], index-k) + (_root(rows[:k]).hex(),)


def _reconstruct(node, index, size, siblings):
    if size == 1:
        _require(not siblings, "extra nodes")
        return node
    _require(siblings, "short proof")
    other = bytes.fromhex(siblings[-1])
    k = _split(size)
    if index < k:
        return _parent(_reconstruct(node, index, k, siblings[:-1]), other)
    return _parent(other, _reconstruct(node, index-k, size-k, siblings[:-1]))


def _receipt(register, request):
    _require(type(register) is Register and type(request) is Request, "scope and original request")
    return _entry(register, request.expected_head, request.writer, request.nonce,
                  _prefixes(register, request))


@dataclass(frozen=True)
class Snapshot:
    scope: str
    head: str
    size: int
    root: str

    def __post_init__(self):
        for field in (self.scope, self.head, self.root):
            _pin(field)
        _require(type(self.size) is int and 1 <= self.size <= CAPACITY, "snapshot size")

    @property
    def commitment(self):
        return _digest(["witness-archive-v1", self.scope, self.head, self.size, self.root])


@dataclass(frozen=True)
class Inclusion:
    index: int
    siblings: tuple[str, ...]

    def __post_init__(self):
        _require(type(self.index) is int and 0 <= self.index < CAPACITY, "receipt position")
        _require(type(self.siblings) is tuple and len(self.siblings) <= 8, "proof length")
        for node in self.siblings:
            _pin(node)


@dataclass(frozen=True)
class Archive:
    """Digests in acceptance order. Protect this copy as private evidence."""
    snapshot: Snapshot
    entries: tuple[str, ...]

    def __post_init__(self):
        _require(type(self.snapshot) is Snapshot and type(self.entries) is tuple and
                 len(self.entries) == self.snapshot.size, "archive shape")
        for row in self.entries:
            _pin(row)
        _require(len(set(self.entries)) == len(self.entries) and
                 self.snapshot.head == self.entries[-1] and
                 self.snapshot.root == _root(self.entries).hex(), "archive mismatch")

    def prove(self, register, request):
        """A missing path cannot establish that a pending request failed."""
        wanted = _receipt(register, request)
        _require(self.snapshot.scope == register.id, "different register")
        if wanted not in self.entries:
            return None
        index = self.entries.index(wanted)
        return Inclusion(index, _siblings(self.entries, index))


def capture(path, register):
    """Owner only. Verify one consistent read and copy just the acceptance digests."""
    _require(type(register) is Register, "register")
    with _transaction(path, readonly=True) as db:
        head, _, receipts, _ = _state(db, register)
        # _state inserts one entry per accepted request in ascending cutoff order.
        rows = tuple(receipts.values())
        _require(rows, "no accepted requests")
        return Archive(Snapshot(register.id, head, len(rows), _root(rows).hex()), rows)


@dataclass(frozen=True)
class Review:
    state: str
    cache_window: str
    receipt: str | None
    authorizes_retry: bool = False
    authorizes_payment: bool = False


def review(register, request, snapshot, proof, *, trusted_commitment, now_ms, cache_end_ms=None):
    """Verify the retained request against a separately authenticated commitment.

    now_ms and the optional exclusive cache boundary come from local policy.
    Cache timing alone says nothing about execution, payment or delivery.
    """
    _pin(trusted_commitment)
    _number(now_ms)
    window = "unknown"
    if cache_end_ms is not None:
        _number(cache_end_ms, 1)
        window = "before_limit" if now_ms < cache_end_ms else "at_or_after_limit"
    original = _receipt(register, request)
    _require(type(snapshot) is Snapshot and snapshot.scope == register.id and
             hmac.compare_digest(snapshot.commitment, trusted_commitment), "untrusted snapshot")
    if proof is None:
        return Review("unknown", window, None)
    _require(type(proof) is Inclusion and proof.index < snapshot.size, "proof position")
    reconstructed = _reconstruct(_leaf(original), proof.index, snapshot.size, proof.siblings)
    _require(hmac.compare_digest(reconstructed.hex(), snapshot.root), "unverified receipt")
    return Review("accepted_in_snapshot", window, original)
