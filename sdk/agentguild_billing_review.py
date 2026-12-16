"""Single-host compare-and-consume for a signed billing handoff.

The ONLY action is one durable local review row. No external work, signature,
authority, money or status request. The database must be the authoritative
queue for this handoff. Never promote a snapshot from another queue to one.
"""
from contextlib import closing, contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import secrets
import sqlite3
import time

from agentguild_batch_terms import _digest, _json, _need, _utc
from agentguild_billing_handoff import billing_revision, compare_handoff
from agentguild_completion import compare_completion, workers_digest

_BYTES = ("card", "ceiling", "commitment", "public_key", "coordinator_key")
_CONFIG = {"clock_error", "read_budget", "session_until", "trusted_until",
           "meter", "seller", "principal", "batch", "rows", "order", "status_binding",
           "ceiling_trusted_until", "last_possible_settlement_local", "original",
           "workers", "max_age", *_BYTES}
_LIMITS = dict(authorizes_read=False, authorizes_payment=False, authorizes_replay=False,
               delivery_proven=False, budget_reserved=False)


def _now():
    value = time.time_ns() // 1_000_000_000
    _need(_utc(value), "invalid_clock")
    return value


def _freeze(config):
    """Copy a bounded caller snapshot once. Further mutations cannot change it."""
    _need(type(config) is dict and set(config) == _CONFIG, "incomplete_plan")
    out = config.copy()
    for k in _BYTES:
        value = out[k]
        _need(type(value) is bytes and 0 < len(value) <= 32768, "missing_terms")
        out[k] = value.hex()
    # Reject ambiguous object keys and arbitrary custom inputs. All inputs
    # originate at the local coordinator, never a forwarded executable object.
    def validate(x, depth=0):
        _need(depth <= 5, "deep_plan")
        if type(x) is dict:
            _need(len(x) <= 128 and all(type(k) is str for k in x), "invalid_keys")
            for child in x.values():
                validate(child, depth+1)
        elif type(x) in (list, tuple):
            _need(len(x) <= 128, "oversize_list")
            for child in x:
                validate(child, depth+1)
        else:
            _need(type(x) is str and len(x) <= 65536 or type(x) is int and 0 <= x < 2**53,
                  "invalid_value")

    validate(out)
    raw = _json(out)
    _need(len(raw) <= 400000, "large_plan")
    snapshot = json.loads(raw)
    for k in _BYTES:
        snapshot[k] = bytes.fromhex(snapshot[k])
    return snapshot, sha256(b"agent-guild/pinned-handoff/1\n" + raw).hexdigest()


def _state(basis, generation, deferred, workers):
    state = dict(basis=basis, generation=generation, deferred=deferred)
    revision = billing_revision(**state)
    roster = workers_digest(workers)
    return dict(work=state, workers=sorted(workers), revision=revision, roster=roster)


def _current(row):
    data = json.loads(row["queue"])
    work = data["work"]
    result = _state(work["basis"], work["generation"], work["deferred"], data["workers"])
    _need(result == data and _json(result) == row["queue"], "inconsistent_queue")
    return result


def _read_result(row):
    if row["verdict"] is None:
        return dict(recorded=False, reason="outstanding", **_LIMITS)
    return dict(recorded=True, verdict=row["verdict"], observed_at=row["decided"],
                revision_sha256=row["reviewed"], workers_sha256=row["roster"],
                checkpoint_sha256=row["answer"], **_LIMITS)


class BillingReview:
    """One private, existing SQLite authority per handoff. Pin its identity separately."""

    @staticmethod
    def create(path, config):
        """Admit a complete, locally authorized plan. Issue exactly one challenge."""
        frozen, pin = _freeze(config)
        work = frozen["original"]
        _need(type(work) is dict and set(work) == {"basis", "generation", "deferred"}, "missing_work")
        queue = _state(work["basis"], work["generation"], work["deferred"], frozen["workers"])
        _need(len(frozen["coordinator_key"]) == 32 and frozen["coordinator_key"] != frozen["public_key"],
              "invalid_coordinator")
        age = frozen["max_age"]
        _need(type(age) is int and 1 <= age <= 60, "invalid_lifetime")
        static = {k:v for k,v in frozen.items() if k not in ("coordinator_key", "original", "max_age")}
        first = _now()
        review = compare_completion(revision=queue["revision"], now=first, **static)
        _need(review["verified_completion"] is True and review["action"] == "verify_binding_locally",
              "unverified_original")
        p = Path(path).absolute()
        os.close(os.open(p, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        identity, challenge = secrets.token_hex(32), secrets.token_hex(32)
        with closing(sqlite3.connect(p.as_uri()+"?mode=rw", uri=True)) as db, db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            issued = _now()
            _need(issued == first, "restart_admission")
            db.execute("""CREATE TABLE handoff (
                slot INTEGER PRIMARY KEY CHECK(slot=1), identity TEXT NOT NULL,
                plan TEXT NOT NULL, challenge TEXT NOT NULL, issued INTEGER NOT NULL,
                changed INTEGER NOT NULL, queue BLOB NOT NULL, verdict TEXT,
                reviewed TEXT, roster TEXT, answer TEXT, decided INTEGER)""")
            db.execute("""INSERT INTO handoff(slot,identity,plan,challenge,issued,changed,queue)
                          VALUES(1,?,?,?,?,?,?)""",
                       (identity, pin, challenge, issued, issued, _json(queue)))
        return identity, challenge

    def __init__(self, path, identity):
        _need(_digest(identity), "missing_identity")
        self.root = Path(path).absolute().as_uri()
        self.identity = identity

    @contextmanager
    def _transaction(self, write=False):
        mode = "rw" if write else "ro"
        with closing(sqlite3.connect(self.root+"?mode="+mode, uri=True, timeout=2.0)) as db, db:
            db.row_factory = sqlite3.Row
            if write:
                db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            rows = db.execute("SELECT * FROM handoff").fetchall()
            _need(len(rows) == 1 and rows[0]["slot"] == 1 and rows[0]["identity"] == self.identity,
                  "different_authority")
            yield db, rows[0]

    def inspect(self, *, recover=False):
        """History only. Set recover=True on the original private file after a crash.

        A read-only connection cannot always roll back a hot SQLite journal.
        No application row is written and no decision is retried.
        """
        _need(type(recover) is bool, "invalid_recovery_flag")
        with self._transaction(write=recover) as (_, row):
            state = _current(row)
            return dict(history=_read_result(row), revision=state["revision"],
                        roster=state["roster"], generation=state["work"]["generation"],
                        **_LIMITS)

    def replace(self, *, expected_revision, basis, deferred, workers):
        """The coordinator's only queue mutation. A stale editor must start over."""
        with self._transaction(True) as (db, row):
            queue = _current(row)
            now = _now()
            _need(row["changed"] <= now and queue["revision"] == expected_revision, "stale_editor")
            updated = _state(basis, queue["work"]["generation"]+1, deferred, workers)
            db.execute("UPDATE handoff SET queue=?, changed=? WHERE slot=1",
                       (_json(updated), now))
            return updated["revision"]

    def consume(self, *, config, challenge, checkpoint):
        """Close one review under the queue writer lock. No outside call is made.

        A valid local plan and issued challenge are necessary to record either
        outcome. An invalid or expired proof records a hold. Any exception or
        loss of the return value means stop and inspect the existing file.
        """
        frozen, pin = _freeze(config)
        _need(_digest(challenge) and type(checkpoint) is bytes and 0 < len(checkpoint) <= 32768,
              "missing_checkpoint")
        digest = sha256(checkpoint).hexdigest()
        with self._transaction(True) as (db, row):
            _need(row["plan"] == pin and row["challenge"] == challenge, "wrong_request")
            _need(row["verdict"] is None, "already_consumed")
            start = _now()
            _need(start >= row["changed"] >= row["issued"], "clock_rollback")
            live = _current(row)
            roster_ok = live["roster"] == workers_digest(frozen["workers"])
            report = compare_handoff(now=start, current=live["work"], checkpoint=checkpoint,
                                     requested_at=row["issued"], challenge=challenge, **frozen)
            ok = (roster_ok and report["verified_handoff"] is True
                  and report["action"] == "verify_binding_locally"
                  and report["reason"] == "check_and_consume_locally")
            # Whole-second rules. If verification crossed a tick, do not
            # extrapolate an earlier price or an unexpired response.
            end = _now()
            _need(end >= start, "clock_rollback")
            verdict = "consistent_at_check" if ok and end == start else "hold"
            r = db.execute("""UPDATE handoff SET verdict=?,reviewed=?,roster=?,answer=?,decided=?,changed=?
                              WHERE slot=1 AND challenge=? AND verdict IS NULL""",
                           (verdict, live["revision"], live["roster"], digest, end, end, challenge))
            _need(r.rowcount == 1, "already_consumed")
            result = _read_result(db.execute("SELECT * FROM handoff").fetchone())
        # The database context has committed. A crash can lose this return
        # value. Inspect the saved outcome instead of issuing a new challenge.
        return result
