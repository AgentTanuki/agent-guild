"""Small, ordered refund histories for workers on one trusted host.

Use only a verified contiguous sequence covering this exact stream. An ID
that merely sorts is insufficient. No external effects, timers or gap skips.
"""
from contextlib import closing, contextmanager
from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import sqlite3

from .agentguild_refund_splits import (
    Plan, Hold, _advance, _digest, _number, _pin, _require, _WORK, _LIMIT,
)

CAPACITY = 256


@dataclass(frozen=True)
class Stream:
    plan: Plan
    authority: str
    initial: int
    numbering: str

    def __post_init__(self):
        _require(type(self.plan) is Plan, "plan")
        _pin(self.authority)
        _number(self.initial)
        _require(self.initial <= _LIMIT - CAPACITY, "sequence range")
        _require(type(self.numbering) is str and self.numbering == "contiguous",
                 "source must guarantee no gaps")

    @property
    def root(self):
        return _digest(["ordered-v1", self.plan.root, self.authority,
                        self.initial, self.numbering])


@dataclass(frozen=True)
class Delivery:
    stream: str
    sequence: int
    event: str
    receipt: str
    units: int

    def __post_init__(self):
        _pin(self.stream)
        _number(self.sequence)
        _pin(self.event)
        _pin(self.receipt)
        _number(self.units, 1)

    def fields(self):
        return (self.stream, self.sequence, self.event, self.receipt, self.units)


@dataclass(frozen=True)
class Reading:
    state: str
    first_missing: int | None
    pending: tuple[int, ...]
    totals: tuple[int, ...]
    # Sequence, canonical event ID and this event's historical increment.
    attributions: tuple[tuple[int, str, tuple[int, ...]], ...]
    checkpoint: str
    authorizes_payment: bool = False


@dataclass(frozen=True)
class Recorded:
    """One historical attribution. A supplied pin can bind an independent copy."""
    sequence: int
    event: str
    increment: tuple[int, ...]
    prefix_digest: str
    compared_to_pin: bool
    authorizes_payment: bool = False


_NO_PIN = object()


_TABLES = (
    """CREATE TABLE stream(
       singleton INTEGER PRIMARY KEY CHECK(singleton=1),
       root TEXT NOT NULL, checkpoint TEXT NOT NULL, conflict TEXT
       ) STRICT""",
    """CREATE TABLE inbox(
       seq INTEGER PRIMARY KEY, event TEXT UNIQUE NOT NULL, receipt TEXT UNIQUE NOT NULL,
       units INTEGER NOT NULL, delta TEXT
       ) STRICT""",
)


@contextmanager
def _open(path, create=None, *, readonly=False):
    try:
        file = Path(path).absolute()
        if create is not None:
            os.close(os.open(file, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        mode = "ro" if readonly else "rw"
        with closing(sqlite3.connect(file.as_uri()+"?mode="+mode, timeout=10,
                                     isolation_level=None, uri=True)) as db:
            if not readonly:
                db.execute("PRAGMA synchronous=FULL")
            _require(db.execute("PRAGMA journal_mode").fetchone()[0] in
                     ("delete", "truncate", "persist", "wal"), "journal disabled")
            db.execute("BEGIN" if readonly else "BEGIN IMMEDIATE")
            if create is not None:
                for sql in _TABLES:
                    db.execute(sql)
                db.execute("INSERT INTO stream VALUES(1,?,?,NULL)",
                           (create.root, _checkpoint(create, (), ())))
            schema = {s for s, in db.execute("SELECT sql FROM sqlite_master WHERE type='table'")}
            _require(schema == set(_TABLES), "unexpected journal schema")
            yield db
            db.commit()
    except (sqlite3.Error, OSError, ValueError, TypeError, OverflowError) as error:
        raise Hold("ordered journal unavailable or inconsistent") from error


def initialize_ordered(path, stream):
    """Initialize once with the *original* authenticated checkpoint."""
    _require(type(stream) is Stream, "stream")
    with _open(path, create=stream):
        pass


def _checkpoint(stream, items, mapped):
    return _digest(["checkpoint", stream.root, [d.fields() for d in items], mapped])


def _bound(stream, d):
    _require(type(d) is Delivery and d.stream == stream.root, "other stream")
    _require(0 <= d.sequence - stream.initial < CAPACITY, "outside history")


def _view(stream, items):
    """Rebuild the longest contiguous prefix. Pending rows have no attribution."""
    w = stream.plan.weights
    _require(sum(d.units for d in items) <= sum(w), "too many units")
    period = sum(w) // math.gcd(*w)
    cursor, total, work = stream.initial, 0, 0
    counts = (0,) * len(w)
    mapped = []
    for d in items:
        if d.sequence != cursor:
            break
        after = total + d.units
        work += len(w) * min(d.units, after % period)
        _require(work <= _WORK, "expansion limit")
        updated = _advance(w, total, counts, after)
        mapped.append((cursor, d.event, tuple(y-x for x, y in zip(counts, updated))))
        cursor, total, counts = cursor+1, after, updated
    pending = tuple(d.sequence for d in items[len(mapped):])
    if pending:
        state = "waiting_for_predecessor"
    elif total == sum(w):
        state = "complete"
    else:
        state = "prefix"
    return Reading(state, None if state == "complete" else cursor, pending,
                   counts, tuple(mapped), _checkpoint(stream, items, mapped))


def _read(db, stream):
    h = db.execute("SELECT root,checkpoint,conflict FROM stream WHERE singleton=1").fetchone()
    _require(h and h[0] == stream.root, "different source, plan or start")
    _require(h[2] is None, "source conflict requires reconciliation")
    records = db.execute("SELECT seq,event,receipt,units,delta FROM inbox ORDER BY seq").fetchall()
    items = [Delivery(stream.root, *r[:4]) for r in records]
    for d in items:
        _bound(stream, d)
    v = _view(stream, items)
    expected = {n: json.dumps(a) for n, _, a in v.attributions}
    _require(v.checkpoint == h[1] and all(expected.get(r[0]) == r[4] for r in records),
             "inconsistent checkpoint or attribution")
    return items, v


def inspect(path, stream):
    """Return a snapshot. Each increment is historical, never an instruction."""
    _require(type(stream) is Stream, "stream")
    with _open(path) as db:
        return _read(db, stream)[1]


def recorded(path, stream, item, *, expected_prefix=_NO_PIN):
    """Read an existing commitment without admitting or quarantining anything.

    A local digest covers the contiguous history through this sequence, even
    after later items arrive. To check an earlier reading, supply its digest
    from trusted storage independent of the journal. A terminal hold, missing
    history, pending entry or mismatch yields no attribution. New evidence,
    including authenticated conflicts, belongs in deliver().
    """
    _require(type(stream) is Stream, "stream")
    _bound(stream, item)
    if expected_prefix is not _NO_PIN:
        _pin(expected_prefix)
    with _open(path, readonly=True) as db:
        rows, view = _read(db, stream)
        # Only the committed prefix is contiguous from the stream's start.
        pos = item.sequence - stream.initial
        _require(pos < len(view.attributions), "no committed binding")
        _require(rows[pos] == item, "sequence binding conflict")
        stop = pos + 1
        digest = _checkpoint(stream, rows[:stop], view.attributions[:stop])
        if expected_prefix is not _NO_PIN:
            _require(digest == expected_prefix, "different committed prefix")
        return Recorded(item.sequence, item.event, view.attributions[pos][2],
                        digest, expected_prefix is not _NO_PIN)


def deliver(path, stream, item):
    """Observe authenticated evidence. Return only after local commit.

    A trusted caller verifies the stream, sequence, order and final receipt
    *before* calling. Two contradictory observations quarantine this history
    persistently, including if one of them is still waiting for a predecessor.
    """
    _require(type(stream) is Stream, "stream")
    _bound(stream, item)
    with _open(path) as db:
        rows, prior = _read(db, stream)
        if item in rows:
            return prior
        collision = any(r.sequence == item.sequence or r.event == item.event or
                        r.receipt == item.receipt for r in rows)
        if collision or sum(x.units for x in rows)+item.units > sum(stream.plan.weights):
            # Commit quarantine BEFORE raising. A rollback must not allow a
            # later predecessor to release a known ambiguous pending record.
            db.execute("UPDATE stream SET conflict=? WHERE singleton=1",
                       (_digest(["conflict", prior.checkpoint, item.fields()]),))
        else:
            rows.append(item)
            rows.sort(key=lambda x: x.sequence)
            view = _view(stream, rows)
            db.execute("INSERT INTO inbox VALUES(?,?,?,?,NULL)", item.fields()[1:])
            for seq, _, increment in view.attributions[len(prior.attributions):]:
                changed = db.execute("UPDATE inbox SET delta=? WHERE seq=? AND delta IS NULL",
                                     (json.dumps(increment), seq))
                _require(changed.rowcount == 1, "unexpected prior assignment")
            db.execute("UPDATE stream SET checkpoint=? WHERE singleton=1", (view.checkpoint,))
            return view
    raise Hold("source conflict requires reconciliation")
