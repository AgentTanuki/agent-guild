"""Single-authority experiment for two independently restorable refund journals.

The witness owner controls this local SQLite file, authentication keys and
receipt sources. Replicas have no file access. This is not a distributed lock.
"""
from contextlib import closing, contextmanager
from dataclasses import dataclass
import hmac
import os
from pathlib import Path
import sqlite3

from .agentguild_refund_sequence import CAPACITY, Stream, _bound, _checkpoint, _view
from .agentguild_refund_splits import Hold, _digest, _pin, _require


@dataclass(frozen=True)
class Register:
    stream: Stream
    rule: str
    instance: str

    def __post_init__(self):
        _require(type(self.stream) is Stream, "stream")
        _pin(self.rule)
        _pin(self.instance)

    @property
    def id(self):
        return _digest(["witness-v1", self.stream.root, self.rule, self.instance])

    @property
    def empty(self):
        return _digest(["no-head", self.id])


@dataclass(frozen=True)
class Request:
    writer: str
    nonce: str
    expected_head: str
    history: tuple

    def __post_init__(self):
        for value in (self.writer, self.nonce, self.expected_head):
            _pin(value)
        _require(type(self.history) is tuple and 1 <= len(self.history) <= CAPACITY, "length")


@dataclass(frozen=True)
class Observation:
    state: str
    current_head: str
    # Present only for this exact accepted request. Never the later head's receipt.
    receipt: str | None
    authorizes_payment: bool = False
    authorizes_retry: bool = False


def _prefixes(register, request):
    _require(type(register) is Register and type(request) is Request, "types")
    s, items = register.stream, request.history
    for seq, item in enumerate(items, s.initial):
        _bound(s, item)
        _require(seq == item.sequence, "gap or reorder")
    _require(len({x.event for x in items}) == len({x.receipt for x in items}) == len(items),
             "duplicate evidence")
    view = _view(s, items)
    return tuple(_checkpoint(s, items[:i], view.attributions[:i]) for i in range(1, len(items)+1))


def _entry(register, previous, writer, nonce, prefixes):
    # Include every prefix so partial database loss cannot silently change recovery.
    return _digest(["accepted-v1", register.id, previous, writer, nonce,
                    register.stream.initial + len(prefixes) - 1, prefixes])


def _mac(key, digest):
    _require(type(key) is bytes and len(key) == 32, "writer key")
    return hmac.digest(key, b"ag.witness.proposal.v1\0" + bytes.fromhex(digest), "sha256")


def authenticate(register, request, writer_key):
    """Writer-side test MAC over this exact register, predecessor, nonce and history."""
    pins = _prefixes(register, request)
    return _mac(writer_key, _entry(register, request.expected_head, request.writer,
                                  request.nonce, pins))


def _verify(register, request, tag, keys):
    # The witness supplies its own authorized writer map. Never take it from a request.
    _require(type(request) is Request and type(keys) is dict and request.writer in keys,
             "unauthorized writer")
    pins = _prefixes(register, request)
    entry = _entry(register, request.expected_head, request.writer, request.nonce, pins)
    _require(type(tag) is bytes and hmac.compare_digest(tag, _mac(keys[request.writer], entry)),
             "bad request authentication")
    return pins, entry


_TABLES = (
    """CREATE TABLE guard(id INTEGER PRIMARY KEY CHECK(id=1),
       scope TEXT NOT NULL, head TEXT NOT NULL) STRICT""",
    """CREATE TABLE prefix(seq INTEGER PRIMARY KEY, digest TEXT NOT NULL) STRICT""",
    """CREATE TABLE accepted(cutoff INTEGER PRIMARY KEY,
       writer TEXT NOT NULL, nonce TEXT NOT NULL, receipt TEXT NOT NULL UNIQUE,
       UNIQUE(writer,nonce)) STRICT""",
)


@contextmanager
def _transaction(path, *, create=False, readonly=False):
    try:
        target = Path(path).absolute()
        if create:
            os.close(os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        mode = "ro" if readonly else "rw"
        with closing(sqlite3.connect(target.as_uri()+"?mode="+mode, timeout=10,
                                     isolation_level=None, uri=True)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            if not readonly:
                db.execute("PRAGMA synchronous=FULL")
            _require(db.execute("PRAGMA journal_mode").fetchone()[0] in
                     ("delete", "truncate", "persist", "wal"), "journal disabled")
            db.execute("BEGIN" if readonly else "BEGIN IMMEDIATE")
            if create:
                for sql in _TABLES:
                    db.execute(sql)
            schema = {sql for sql, in db.execute("SELECT sql FROM sqlite_master WHERE sql IS NOT NULL")}
            _require(schema == set(_TABLES), "witness schema")
            yield db
            db.commit()
    except (sqlite3.Error, OSError, ValueError, TypeError, OverflowError) as exc:
        raise Hold("witness unavailable") from exc


def initialize(path, register):
    """Once on the independent host. Never initialize on recovery or lookup."""
    _require(type(register) is Register, "register")
    with _transaction(path, create=True) as db:
        db.execute("INSERT INTO guard VALUES (1,?,?)", (register.id, register.empty))


def _state(db, register):
    start = register.stream.initial
    row = db.execute("SELECT scope, head FROM guard WHERE id=1").fetchone()
    _require(row and row[0] == register.id, "wrong witness")
    pins = []
    for seq, digest in db.execute("SELECT seq,digest FROM prefix ORDER BY seq"):
        _require(seq == start + len(pins) and len(pins) < CAPACITY, "inconsistent sequence")
        _pin(digest)
        pins.append(digest)
    previous = register.empty
    receipts, cuts, count = {}, set(), 0
    for cutoff, writer, nonce, receipt in db.execute(
            "SELECT cutoff,writer,nonce,receipt FROM accepted ORDER BY cutoff"):
        _pin(writer)
        _pin(nonce)
        _require(count < cutoff - start + 1 <= len(pins), "inconsistent cutoff")
        count = cutoff - start + 1
        _require(receipt == _entry(register, previous, writer, nonce, pins[:count]),
                 "broken acceptance chain")
        receipts[writer, nonce] = previous = receipt
        cuts.add(count)
    _require(count == len(pins) and previous == row[1], "inconsistent head")
    return previous, tuple(pins), receipts, cuts


def _prior(receipts, request, entry):
    old = receipts.get((request.writer, request.nonce))
    _require(old is None or old == entry, "nonce reused with different request")
    return old


def advance(path, register, request, tag, *, keys):
    """Accept a strictly extending proposal once, or identify an exact duplicate."""
    pins, entry = _verify(register, request, tag, keys)
    with _transaction(path) as db:
        head, before, receipts, _ = _state(db, register)
        if _prior(receipts, request, entry):
            return Observation("already_accepted", head, entry)
        _require(request.expected_head == head, "stale writer")
        _require(len(pins) > len(before), "no extension")
        _require(pins[:len(before)] == before, "history fork")
        start = register.stream.initial
        db.executemany("INSERT INTO prefix VALUES (?,?)",
                       enumerate(pins[len(before):], start + len(before)))
        db.execute("INSERT INTO accepted VALUES (?,?,?,?)",
                   (start+len(pins)-1, request.writer, request.nonce, entry))
        updated = db.execute("UPDATE guard SET head=? WHERE id=1 AND head=?", (entry, head))
        _require(updated.rowcount == 1, "lost compare and set")
        return Observation("accepted", entry, entry)


def recover(path, register, request, tag, *, keys):
    """Read-only reconciliation. An included prefix is weaker than a receipt."""
    pins, entry = _verify(register, request, tag, keys)
    with _transaction(path, readonly=True) as db:
        head, before, receipts, cuts = _state(db, register)
        if _prior(receipts, request, entry):
            return Observation("ack_recovered", head, entry)
        shared = min(len(pins), len(before))
        if pins[:shared] != before[:shared]:
            state = "conflicting_history"
        elif len(pins) > len(before):
            state = "no_receipt_yet"
        elif len(pins) in cuts:
            state = "checkpoint_by_other_request"
        else:
            state = "prefix_only"
        return Observation(state, head, None)
