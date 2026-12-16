"""Observe partial returns against a fixed allocation. Python 3.10+ stdlib.

No network or payments. A trusted local caller authenticates the job, terms,
receipt, external event ID, ordering and amount before calling observe().
One SQLite file on one host. See verifiers/refund-splits/README.md.
"""
from contextlib import closing, contextmanager
from dataclasses import dataclass
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
import sqlite3

_DOMAIN = "ag.refund_split.v1"
_LIMIT = 2**63 - 1
_WORK = 1_000_000  # max positions examined in one expansion


class Hold(Exception):
    """Cannot establish this transition. No authority to spend or retry."""


def _require(condition, reason):
    if not condition:
        raise Hold(reason)


def _digest(value):
    return sha256(json.dumps([_DOMAIN, value], separators=(",", ":")).encode()).hexdigest()


def _pin(value):
    _require(type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value), "need SHA-256 hex")


def _number(value, lower=0):
    _require(type(value) is int and lower <= value <= _LIMIT, "minor units")


@dataclass(frozen=True)
class Plan:
    scope: str
    shares: tuple[tuple[str, int], ...]

    def __post_init__(self):
        _pin(self.scope)
        _require(type(self.shares) is tuple and 1 <= len(self.shares) <= 64, "shares")
        last = ""
        for pair in self.shares:
            _require(type(pair) is tuple and len(pair) == 2, "pair")
            name, value = pair
            _require(type(name) is str and re.fullmatch(r"[A-Za-z0-9._-]{1,64}", name)
                     and last < name, "unique ascending ASCII IDs")
            _number(value)
            last = name
        _number(sum(self.weights), 1)

    @property
    def weights(self):
        return tuple(v for _, v in self.shares)

    @property
    def root(self):
        return _digest(["plan", self.scope, self.shares])


def _bound(w, at, counts):
    _require(len(w) == len(counts) and sum(counts) == at, "total")
    total = sum(w)
    for value, weight in zip(counts, w):
        _number(value)
        _require(abs(value * total - at * weight) < total and value <= weight, "quota")


def _advance(w, before, counts, after):
    total = sum(w)
    _require(0 <= before <= after <= total, "outside allocation")
    _bound(w, before, counts)
    # Every full period ends at an exact integer allocation. Skip those
    # periods even when a new observation spans many millions of units.
    common = math.gcd(*w)
    period = total // common
    cycles, tail = divmod(after, period)
    if before <= after - tail:
        start = cycles * period
        a = [cycles * (q // common) for q in w]
    else:
        start = before
        a = list(counts)
    _require((after - start) * len(w) <= _WORK, "expansion limit")
    for t in range(start + 1, after + 1):
        choice = min((((a[i]+1) * total + q - 1) // q, i)
                     for i, q in enumerate(w) if q and a[i] * total < t * q)
        due, i = choice
        _require(t <= due, "late unit")
        a[i] += 1
    _bound(w, after, a)
    _require(all(x <= y for x, y in zip(counts, a)), "decrease")
    return tuple(a)


def prefix(plan, total):
    """Return cumulative counts in the fixed plan order. No storage."""
    _require(type(plan) is Plan, "plan")
    _number(total)
    return _advance(plan.weights, 0, (0,) * len(plan.shares), total)


@dataclass(frozen=True)
class Observation:
    prior: str
    event: str
    receipt: str
    units: int

    def __post_init__(self):
        for pin in (self.prior, self.event, self.receipt):
            _pin(pin)
        _number(self.units, 1)


@dataclass(frozen=True)
class Result:
    disposition: str
    latest_head: str
    latest_counts: tuple[int, ...]
    event_head: str
    event_increment: tuple[int, ...]
    authorizes_payment: bool = False


def _link(plan, row, start, counts):
    return _digest(["entry", plan.root, row.prior, row.event, row.receipt,
                    row.units, start, counts])


_SCHEMA = """CREATE TABLE observations(
    event TEXT PRIMARY KEY NOT NULL,
    receipt TEXT NOT NULL UNIQUE,
    scope TEXT NOT NULL,
    root TEXT NOT NULL,
    prior TEXT NOT NULL,
    units INTEGER NOT NULL CHECK(units>0),
    total INTEGER NOT NULL CHECK(total>=units),
    start TEXT NOT NULL,
    finish TEXT NOT NULL,
    head TEXT NOT NULL UNIQUE,
    UNIQUE(scope, prior),
    UNIQUE(scope, total)
) STRICT"""


@contextmanager
def _db(path, *, create=False):
    try:
        file = Path(path).absolute()
        if create:
            os.close(os.open(file, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        with closing(sqlite3.connect(file.as_uri() + "?mode=rw", uri=True, timeout=10,
                                     isolation_level=None)) as con:
            con.row_factory = sqlite3.Row
            con.execute("PRAGMA synchronous=FULL")
            _require(con.execute("PRAGMA journal_mode").fetchone()[0] in
                     ("delete", "truncate", "persist", "wal"), "journal disabled")
            con.execute("BEGIN IMMEDIATE")
            if create:
                con.execute(_SCHEMA)
            spec = con.execute("SELECT sql FROM sqlite_master WHERE type='table' "
                               "AND name='observations'").fetchone()
            _require(spec and spec[0] == _SCHEMA, "journal schema")
            yield con
            con.commit()
    except (sqlite3.Error, OSError, ValueError, TypeError, OverflowError) as error:
        raise Hold("journal unavailable or inconsistent") from error


def initialize(path):
    """Create once on a trusted volume. Never reinitialize missing state."""
    with _db(path, create=True):
        pass


def _check(plan, record):
    _require(record["root"] == plan.root and record["scope"] == plan.scope, "different plan")
    row = Observation(record["prior"], record["event"], record["receipt"], record["units"])
    total = record["total"]
    before = total - row.units
    _require((before == 0) == (row.prior == plan.root), "root mismatch")
    start = tuple(json.loads(record["start"]))
    finish = tuple(json.loads(record["finish"]))
    _require(finish == _advance(plan.weights, before, start, total), "counts")
    _bound(plan.weights, total, finish)
    _require(record["head"] == _link(plan, row, start, finish), "damaged link")
    return row, finish, tuple(y-x for x, y in zip(start, finish))


def observe(path, plan, row):
    """Record one already-verified event or replay it. Returns after COMMIT.

    A held, lost or delayed result conveys no information about remote effects.
    A caller can repeat the *identical observation*, never an external action.
    """
    _require(type(plan) is Plan and type(row) is Observation, "plan and observation")
    with _db(path) as con:
        last = con.execute("SELECT * FROM observations WHERE scope=? ORDER BY total DESC LIMIT 1",
                           (plan.scope,)).fetchone()
        current = plan.root
        start = (0,) * len(plan.shares)
        if last is not None:
            _, start, _ = _check(plan, last)
            current = last["head"]
        prior = con.execute("SELECT * FROM observations WHERE event=?", (row.event,)).fetchone()
        if prior is not None:
            registered, _, delta = _check(plan, prior)
            _require(registered == row, "event conflict")
            return Result("already_recorded", current, start, prior["head"], delta)
        _require(row.prior == current, "wrong predecessor")
        total = sum(start) + row.units
        finish = _advance(plan.weights, sum(start), start, total)
        link = _link(plan, row, start, finish)
        delta = tuple(y-x for x, y in zip(start, finish))
        con.execute("INSERT INTO observations VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (row.event, row.receipt, plan.scope, plan.root, current, row.units,
                     total, json.dumps(start), json.dumps(finish), link))
        return Result("recorded", link, finish, link, delta)
