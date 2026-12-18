"""Offline comparison of full, signed allocations of a single payment event.

Inputs are separately authenticated terms and a claimant packet, each in the
small canonical wire format below. No settlement, network, or signing calls.
The optional journal needs an existing trusted private directory on one host.
"""
from contextlib import closing, contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey


PROTOCOL = "agent-guild/allocation-journal/v1"
MAX_BYTES = 65536
KEY = re.compile("[a-f0-9]{64}")
SIGNATURE = re.compile("[a-f0-9]{128}")
UINT = re.compile("(?:0|[1-9][0-9]{0,77})")
LIMIT = 2**256 - 1


def _need(value):
    if not value:
        raise ValueError("invalid allocation")


def _fields(x, names):
    _need(type(x) is dict and set(x) == set(names.split()))


def _token(value):
    _need(type(value) is str and KEY.fullmatch(value) and value != "0"*64)
    return value


def _units(n, positive=False):
    _need(type(n) is str and UINT.fullmatch(n))
    v = int(n)
    _need(int(positive) <= v <= LIMIT)
    return v


def wire(x):
    """Canonical JSON on this schema's restricted ASCII domain."""
    return json.dumps(x, sort_keys=True, ensure_ascii=True, allow_nan=False,
                      separators=(",", ":")).encode("ascii")


def _parse(data):
    _need(type(data) is bytes and 0 < len(data) <= MAX_BYTES)
    obj = json.loads(data.decode("ascii"))
    # Also rejects duplicate field names, trailing data, whitespace, BOM and -0.
    _need(wire(obj) == data)
    return obj


def _digest(kind, value):
    return sha256(wire({"protocol": PROTOCOL, "kind": kind, "value": value})).hexdigest()


def _event(event):
    _fields(event, "ledger transaction position")
    _token(event["ledger"])
    _token(event["transaction"])
    _need(type(event["position"]) is int and 0 <= event["position"] < 2**32)
    # The event identity is independent of the submitting party, the list of
    # jobs and the contract version. Re-labelling a job cannot open a new slot.
    return _digest("payment-event", event)


def _policy(raw):
    policy = _parse(raw)
    _fields(policy, "event asset recipient total jobs payer custodian terms")
    event = _event(policy["event"])
    for field in ("asset", "recipient", "payer", "terms"):
        _token(policy[field])
    if policy["custodian"] is not None:
        _need(_token(policy["custodian"]) != policy["payer"])
    total = _units(policy["total"], True)
    rows = policy["jobs"]
    _need(type(rows) is list and 1 <= len(rows) <= 128)
    caps = {}
    previous = ""
    for row in rows:
        _fields(row, "job cap")
        name = _token(row["job"])
        _need(previous < name)
        previous = name
        caps[name] = _units(row["cap"], True)
    _need(total <= sum(caps.values()))
    return policy, event, total, caps


def _claim(raw_terms, raw_parts, signer):
    terms, slot, total, caps = _policy(raw_terms)
    _need(_token(signer) in (terms["payer"], terms["custodian"]))
    parts = _parse(raw_parts)
    _need(type(parts) is list and len(parts) == len(caps))
    amount = 0
    for part, job in zip(parts, caps):
        _fields(part, "job units")
        _need(part["job"] == job)
        n = _units(part["units"])
        _need(n <= caps[job])
        amount += n
    _need(amount == total)
    claim = dict(slot=slot, policy=_digest("agreed-scope", terms), allocation=parts)
    obj = dict(protocol=PROTOCOL, kind="attest-full-allocation", signer=signer, claim=claim)
    return obj


def signing_bytes(terms, parts, signer):
    """For offline inspection before a separately authorized Ed25519 signature.

    Pass only trusted context and an explicitly agreed allocation. The return
    value binds this key to the complete partition and the prior agreement.
    """
    return wire(_claim(terms, parts, signer))


def _proof(terms, packet):
    obj = _parse(packet)
    _fields(obj, "statement signature")
    msg, sig = obj["statement"], obj["signature"]
    _fields(msg, "protocol kind signer claim")
    _fields(msg["claim"], "slot policy allocation")
    actual = _claim(terms, wire(msg["claim"]["allocation"]), msg["signer"])
    _need(wire(msg) == wire(actual))
    _need(type(sig) is str and SIGNATURE.fullmatch(sig))
    key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(msg["signer"]))
    key.verify(bytes.fromhex(sig), wire(msg))
    # The two permitted signers can corroborate one allocation. A second
    # signature or a duplicate delivery must never increase the amount.
    return actual["claim"]["slot"], _digest("complete-allocation", actual["claim"])


def _result(reason, **fields):
    return dict(protocol=PROTOCOL, decision="hold", authorized_actions=[], reason=reason,
                credit_units=None, network_requests=0, settlement_verified=False,
                bookable=False, signer_authority_verified=False, **fields)


INVALID = (ValueError, TypeError, InvalidSignature, KeyError, OverflowError, RecursionError)


def inspect(terms, packet):
    """Check one signature and allocation against the caller's independent terms."""
    try:
        slot, allocation = _proof(terms, packet)
        return _result("signature_matches", event=slot, allocation=allocation)
    except INVALID:
        return _result("invalid_packet")


def compare(terms, packets):
    """Do the supplied packets agree? No files opened. Byte strings only."""
    try:
        _need(type(packets) in (list, tuple) and 1 <= len(packets) <= 256)
        distinct = {_proof(terms, raw) for raw in packets}
        return _result("one_allocation_in_sample" if len(distinct) == 1 else "conflict",
                       packets=len(packets), allocations=len(distinct))
    except INVALID:
        return _result("invalid_packet")

STORAGE = (OSError, ValueError, TypeError, sqlite3.Error, OverflowError, RuntimeError)


def _uri(path):
    p = Path(path).absolute()
    _need(p.resolve(strict=True) == p and p.is_file())
    return p.as_uri() + "?mode=rw"


@contextmanager
def _transaction(path):
    with closing(sqlite3.connect(_uri(path), uri=True, timeout=8, isolation_level=None)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA synchronous=FULL")
        _need(db.execute("PRAGMA journal_mode").fetchone()[0] in ("delete", "wal"))
        db.execute("BEGIN IMMEDIATE")
        try:
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise


def provision(path):
    """Create once at a new local path. Save the returned identity separately.

    The caller owns folder permissions, all other local access and backups.
    Never recreate a missing journal during a receipt check.
    """
    p = Path(path).absolute()
    _need(p.resolve() == p)
    os.close(os.open(p, os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600))
    identity = secrets.token_hex(32)
    with _transaction(p) as db:
        db.execute("CREATE TABLE identity (pin TEXT PRIMARY KEY NOT NULL)")
        db.execute("INSERT INTO identity VALUES (?)", (identity,))
        db.execute("""CREATE TABLE evidence (
            event TEXT PRIMARY KEY NOT NULL,
            first_digest TEXT NOT NULL,
            other_digest TEXT CHECK (other_digest IS NULL OR other_digest <> first_digest)
        ) WITHOUT ROWID""")
    return identity


def _record(db, identity, slot):
    _need(db.execute("SELECT pin FROM identity LIMIT 2").fetchall() == [(_token(identity),)])
    rows = db.execute("SELECT first_digest,other_digest FROM evidence WHERE event=? LIMIT 2",
                      (_token(slot),)).fetchall()
    if not rows:
        return None, None
    (a, b), = rows
    _token(a)
    if b is not None:
        _need(_token(b) != a)
    return a, b


def observe(path, identity, terms, packet):
    """Compare and record a valid digest under one write lock. Never settle."""
    try:
        slot, allocation = _proof(terms, packet)
    except INVALID:
        return _result("invalid_packet")
    try:
        with _transaction(path) as db:
            first, other = _record(db, identity, slot)
            if other is not None:
                reason = "conflict"
            elif first is None:
                db.execute("INSERT INTO evidence VALUES (?, ?, NULL)", (slot, allocation))
                reason = "first_observation"
            elif first == allocation:
                reason = "repeat_observation"
            else:
                db.execute("UPDATE evidence SET other_digest=? WHERE event=?", (allocation, slot))
                reason = "conflict"
            a, b = _record(db, identity, slot)
            _need(a is not None and (b is not None if reason == "conflict" else b is None and a == allocation))
        return _result(reason, event=slot, journal=identity)
    except STORAGE:
        return _result("journal_unavailable")


def status(path, identity, event):
    """Recheck the shared state from a trusted event identifier. No credit."""
    try:
        slot = _event(_parse(event))
    except INVALID:
        return _result("invalid_event")
    try:
        with _transaction(path) as db:
            first, other = _record(db, identity, slot)
        if other is not None:
            return _result("conflict", event=slot, journal=identity)
        if first is None:
            return _result("unseen", event=slot, journal=identity)
        return _result("one_allocation_observed", event=slot, journal=identity, allocation=first)
    except STORAGE:
        return _result("journal_unavailable")
