"""Bound failed job-source checks on one host. Python 3.10+, standard library.

Local bookkeeping only. No transport, job decisions, payment or background work.
Use a trusted private directory, one original database, independent identity pin,
a reliable UTC clock and callers enforcing the same free read-only policy.
"""
from contextlib import closing, contextmanager
from hashlib import sha256
import os
from pathlib import Path
import secrets
import sqlite3
import time

_NS = 10**9
_INTERVAL = 8 * 3600 * _NS
_WINDOW = 3 * _INTERVAL
_OUTCOMES = ("source_unavailable", "response_received", "stop")


class Hold(Exception):
    """Do nothing. Do not replace a missing database or retry a lost read."""


def _require(ok):
    if not ok:
        raise Hold("source check on hold")


def _digest(value):
    _require(type(value) is bytes and 1 <= len(value) <= 65536)
    return sha256(value).digest()


def _utc():
    now = time.time_ns()
    _require(type(now) is int and 0 < now < 2**62)
    return now


def _seconds(value):
    return (value + _NS - 1) // _NS


class SourceQueue:
    """Count distinct reservations, even if all responses have identical bytes."""

    @staticmethod
    def create(path):
        """One-time setup. Protect and independently retain the returned identity."""
        file = Path(path).absolute()
        os.close(os.open(file, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        identity = secrets.token_hex(32)
        with closing(sqlite3.connect(file.as_uri() + "?mode=rw", uri=True)) as db, db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE identity(pin TEXT PRIMARY KEY)")
            db.execute("INSERT INTO identity VALUES(?)", (identity,))
            db.execute("CREATE TABLE jobs(job BLOB PRIMARY KEY, route BLOB NOT NULL, "
                       "started INTEGER NOT NULL, cutoff INTEGER NOT NULL, clock INTEGER NOT NULL)")
            db.execute("CREATE TABLE attempts(job BLOB NOT NULL, n INTEGER NOT NULL, "
                       "reserved INTEGER NOT NULL, ticket BLOB NOT NULL, finished INTEGER, "
                       "outcome TEXT, evidence BLOB, eligible INTEGER, PRIMARY KEY(job,n))")
        return identity

    def __init__(self, path, identity):
        _require(type(identity) is str and len(identity) == 64)
        self._url = Path(path).absolute().as_uri() + "?mode=rw"
        self._identity = identity

    @contextmanager
    def _lock(self):
        try:
            with closing(sqlite3.connect(self._url, uri=True)) as db, db:
                db.execute("PRAGMA synchronous=FULL")
                db.execute("BEGIN IMMEDIATE")
                _require(db.execute("SELECT pin FROM identity").fetchall() == [(self._identity,)])
                db.row_factory = sqlite3.Row
                yield db, _utc()
        except sqlite3.Error as exc:
            raise Hold("source journal unavailable or already registered") from exc

    def register(self, job, route, *, stop_before):
        """Bind one stable local job alias to one request. No rollover or reset."""
        _require(type(stop_before) is int and 0 < stop_before < 2**33)
        with self._lock() as (db, now):
            cutoff = min(stop_before * _NS, now + _WINDOW)
            _require(now < cutoff)
            db.execute("INSERT INTO jobs VALUES(?,?,?,?,?)",
                       (_digest(job), _digest(route), now, cutoff, now))

    @staticmethod
    def _get(db, now, job, route):
        key = _digest(job)
        plan = db.execute("SELECT * FROM jobs WHERE job=? AND route=?",
                          (key, _digest(route))).fetchone()
        _require(plan is not None and plan["started"] <= plan["clock"] <= now)
        db.execute("UPDATE jobs SET clock=? WHERE job=?", (now, key))
        entries = db.execute("SELECT * FROM attempts WHERE job=? ORDER BY n LIMIT 4",
                             (key,)).fetchall()
        _require(len(entries) <= 3)
        due = plan["started"]
        state = "not_checked"
        for i, entry in enumerate(entries, 1):
            _require(entry["n"] == i and due is not None and
                     due <= entry["reserved"] <= now and entry["reserved"] < plan["cutoff"])
            state = entry["outcome"]
            due = entry["eligible"]
            if state is None:
                _require(entry["finished"] is None and entry["evidence"] is None and due is None)
                state = "in_flight"
            else:
                _require(state in _OUTCOMES and entry["reserved"] <= entry["finished"] <= now
                         and len(entry["evidence"]) == 32)
                if state == "source_unavailable":
                    _require(due is not None and due >= entry["finished"] + _INTERVAL)
                else:
                    _require(due is None)
        if due is not None and (len(entries) == 3 or now >= plan["cutoff"]
                                or _seconds(due) * _NS >= plan["cutoff"]):
            state, due = "stale_unchecked", None
        return key, plan, entries, state, due

    def reserve(self, job, route, *, free_read_only, payment_disabled, redirects_disabled):
        """Durably count one attempt before any I/O. Never reissue a ticket."""
        _require(all(x is True for x in (free_read_only, payment_disabled, redirects_disabled)))
        ticket = None
        with self._lock() as (db, now):
            key, _, entries, _, due = self._get(db, now, job, route)
            if due is not None and now >= due:
                ticket = secrets.token_bytes(32)
                db.execute("INSERT INTO attempts VALUES(?,?,?,?,NULL,NULL,NULL,NULL)",
                           (key, len(entries) + 1, now, _digest(ticket)))
        # Keep the observed clock even when there was no slot.
        _require(ticket is not None)
        return ticket

    def finish(self, job, route, ticket, *, outcome, evidence, retry_after=0):
        """Close an attempt. Only a known transient outage permits another slot.

        evidence is a bounded private byte record, e.g. a status plus a digest
        of the observed bytes. Only its digest is stored. Never include secrets.
        """
        _require(type(outcome) is str and outcome in _OUTCOMES)
        _require(type(retry_after) is int and 0 <= retry_after <= 2**32 - 1)
        _require(not retry_after or outcome == "source_unavailable")
        with self._lock() as (db, now):
            key, _, entries, state, _ = self._get(db, now, job, route)
            _require(state == "in_flight" and entries[-1]["ticket"] == _digest(ticket))
            due = None
            if outcome == "source_unavailable":
                due = now + max(_INTERVAL, retry_after * _NS)
            db.execute("UPDATE attempts SET finished=?, outcome=?, evidence=?, eligible=? "
                       "WHERE job=? AND n=?", (now, outcome, _digest(evidence), due, key, len(entries)))

    def inspect(self, job, route):
        """Return accounting for one request. A due time carries no authorization."""
        with self._lock() as (db, now):
            _, plan, entries, state, due = self._get(db, now, job, route)
            events = [{"attempt": e["n"], "reserved_ns": e["reserved"],
                       "finished_ns": e["finished"], "outcome": e["outcome"],
                       "evidence_sha256": e["evidence"].hex() if e["evidence"] else None}
                      for e in entries]
            return {"state": state, "job_status": "unknown", "route_sha256": plan["route"].hex(),
                    "checks_used": len(events), "cutoff_ns": plan["cutoff"],
                    "next_check_at": _seconds(due) if due is not None else None,
                    "history": events, "authorizes_work": False, "authorizes_payment": False}
