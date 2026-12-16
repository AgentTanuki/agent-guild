"""Coordinate existing-job status reads on one host. Python 3.10+, standard library.

No HTTP, payment, redirects, signatures, account data or automatic retry. Each
caller must independently verify its read-only route, binding, permissions and
transport. A journal token is local bookkeeping only. Use one trusted SQLite
file and separately pinned identity for all workers, with a reliable UTC clock.
"""

from contextlib import closing, contextmanager
from hashlib import sha256
import os
from pathlib import Path
import secrets
import sqlite3
import time

_NS = 1_000_000_000
_TERMINAL = ("verified_result", "payment_required", "redirect", "conflict",
             "inconclusive", "failed")


class Hold(Exception):
    """Keep the order on hold. No permission to pay, retry or follow a link."""


def _integer(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise Hold("invalid limit or time")
    return value


def _digest(value):
    if type(value) is not bytes or not value:
        raise Hold("nonempty local binding required")
    return sha256(value).digest()


def _now():
    return _integer(time.time_ns(), 1, 2**62-1)


def _second(ns):
    return (ns + _NS - 1) // _NS


class StatusJournal:
    @staticmethod
    def create(path):
        """Provision exactly once in a private directory. Preserve the ID separately."""
        p = Path(path).absolute()
        os.close(os.open(p, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        identity = secrets.token_hex(32)
        with closing(sqlite3.connect(p.as_uri() + "?mode=rw", uri=True)) as db, db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE status_journal(identity TEXT PRIMARY KEY)")
            db.execute("INSERT INTO status_journal VALUES (?)", (identity,))
            db.execute("""CREATE TABLE lookups(
                intent BLOB PRIMARY KEY, binding BLOB NOT NULL UNIQUE,
                max_reads INTEGER NOT NULL, delay INTEGER NOT NULL, deadline INTEGER NOT NULL,
                reads INTEGER NOT NULL, changed INTEGER NOT NULL, eligible INTEGER NOT NULL,
                state TEXT NOT NULL, claim BLOB UNIQUE)""")
        return identity

    def __init__(self, path, identity):
        if type(identity) is not str or len(identity) != 64:
            raise Hold("pinned journal identity required")
        location = Path(path).absolute().as_uri()
        self.uri = location + "?mode=rw"
        self._read_uri = location + "?mode=ro"
        self.identity = identity

    @contextmanager
    def _transaction(self, *, read_only=False, no_wait=False):
        uri = self._read_uri if read_only else self.uri
        options = {"timeout": 0} if no_wait else {}
        try:
            with closing(sqlite3.connect(uri, uri=True, **options)) as db, db:
                db.row_factory = sqlite3.Row
                if read_only:
                    # Pin identity and row to one snapshot without reserving the writer.
                    db.execute("BEGIN")
                else:
                    db.execute("PRAGMA synchronous=FULL")
                    db.execute("BEGIN IMMEDIATE")
                ids = db.execute("SELECT identity FROM status_journal").fetchall()
                if len(ids) != 1 or ids[0][0] != self.identity:
                    raise Hold("different journal")
                yield db
        except sqlite3.Error as exc:
            raise Hold("journal unavailable or binding in use") from exc

    def watch(self, intent, lookup, *, max_reads, min_interval, deadline, initial_wait=0):
        """Pin one plan. Delay in whole seconds, deadline in Unix seconds.

        intent is the original order identity. lookup binds the principal,
        exact seller, method and task-specific status target. Use private
        high-entropy labels. Never pass a credential or payment header.
        """
        limits = (_integer(max_reads, 1, 1024), _integer(min_interval, 1, 86400) * _NS,
                  _integer(deadline, 1, 2**32-1) * _NS)
        wait = _integer(initial_wait, 0, 2**32-1) * _NS
        with self._transaction() as db:
            now = _now()
            if now + wait >= limits[-1]:
                raise Hold("no read before deadline")
            db.execute("INSERT INTO lookups VALUES (?, ?, ?, ?, ?, 0, ?, ?, 'waiting', NULL)",
                       (_digest(intent), _digest(lookup), *limits, now, now + wait))

    @staticmethod
    def _row(db, intent, lookup, now):
        row = db.execute("SELECT * FROM lookups WHERE intent=? AND binding=?",
                         (_digest(intent), _digest(lookup))).fetchone()
        if row is None or now < row["changed"]:
            raise Hold("missing or different plan, or clock moved backwards")
        return row

    def claim(self, intent, lookup, *, verified_free_read, payment_disabled, redirects_disabled):
        """Reserve one status read before I/O. No lease expiry or automatic takeover."""
        if not all(v is True for v in (verified_free_read, payment_disabled, redirects_disabled)):
            raise Hold("require a verified free read without automatic payments or redirects")
        with self._transaction() as db:
            now = _now()
            row = self._row(db, intent, lookup, now)
            if (row["state"] != "waiting" or row["claim"] is not None
                    or row["reads"] >= row["max_reads"] or not row["eligible"] <= now < row["deadline"]):
                raise Hold("no slot for a status read")
            ticket = secrets.token_bytes(32)
            db.execute("UPDATE lookups SET reads=reads+1, changed=?, state='in_flight', claim=? "
                       "WHERE intent=?", (now, _digest(ticket), row["intent"]))
        return ticket

    def record(self, intent, lookup, ticket, *, outcome, retry_after_seconds=None):
        """Only a verified pending result can schedule a later read.

        A pending outcome requires an explicit delay. Supply zero if the seller
        gave none. Hold on a malformed delay. No status code proves delivery.
        """
        if type(outcome) is not str or outcome not in ("pending", *_TERMINAL):
            raise Hold("unknown outcome")
        if outcome == "pending":
            wait = _integer(retry_after_seconds, 0, 2**32-1) * _NS
        elif retry_after_seconds is not None:
            raise Hold("unexpected retry interval")
        with self._transaction() as db:
            now = _now()
            row = self._row(db, intent, lookup, now)
            if row["state"] != "in_flight" or row["claim"] != _digest(ticket):
                raise Hold("wrong or used claim")
            state, eligible = outcome, 0
            if outcome == "pending":
                eligible = now + max(wait, row["delay"])
                if row["reads"] >= row["max_reads"]:
                    state = "limit_reached"
                elif eligible >= row["deadline"]:
                    state = "deadline"
                else:
                    state = "waiting"
            db.execute("UPDATE lookups SET state=?, changed=?, eligible=?, claim=NULL WHERE intent=?",
                       (state, now, eligible if state == "waiting" else 0, row["intent"]))

    def inspect(self, intent, lookup):
        """Last committed snapshot. It can be stale. A fresh claim is still required."""
        with self._transaction(read_only=True) as db:
            now = _now()
            row = self._row(db, intent, lookup, now)
            state = row["state"]
            if state == "waiting" and now >= row["deadline"]:
                state = "deadline"
            return {"state": state, "reads": row["reads"], "max_reads": row["max_reads"],
                    "deadline": _second(row["deadline"]),
                    "next_check_at": _second(row["eligible"]) if state == "waiting" else None,
                    "authorizes_payment": False, "authorizes_replay": False}

    def wait_plan(self, intent, lookup, *, stop_at):
        """Read a local snapshot and bound this wait. Never grants a remote read.

        stop_at is an absolute, exclusive UTC second. Keep the same value on
        handoff. The shared plan can shorten it. No lease, changes or sleeping.
        Nanosecond values use decimal strings so JSON readers do not round them.
        """
        limit = _integer(stop_at, 1, 2**32 - 1) * _NS
        with self._transaction(read_only=True, no_wait=True) as db:
            started = _now()
            row = self._row(db, intent, lookup, started)
        # Reading the snapshot itself can cross the boundary. A timestamp in
        # the row is neither the commit time nor when a caller saw the result.
        now = _now()
        if now < started:
            raise Hold("clock moved backwards")
        state = row["state"]
        if state not in ("in_flight", "waiting", "deadline", "limit_reached", *_TERMINAL):
            raise Hold("unknown status")
        cutoff = min(limit, row["deadline"])
        eligible = row["eligible"]
        review = None
        decision = "stop_unresolved"
        if state == "verified_result":
            decision = "result_seen" if now < cutoff else "result_seen_after_cutoff"
        elif now < cutoff:
            if state == "in_flight":
                decision = "wait_for_local_record"
            elif state == "waiting" and eligible < cutoff and row["reads"] < row["max_reads"]:
                if now < eligible:
                    decision = "wait_to_review"
                    review = str(eligible)
                else:
                    decision = "review_free_terms"
        return {
            "decision": decision, "local_state": state,
            "reserved_reads": row["reads"], "read_limit": row["max_reads"],
            "cutoff": cutoff // _NS, "observed_ns": str(now),
            "recorded_ns": str(row["changed"]), "review_at_ns": review,
            "authorizes_read": False, "authorizes_payment": False, "authorizes_replay": False,
        }
