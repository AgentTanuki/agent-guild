"""Receiver-side job recovery for cooperating agents. Python 3.10+, stdlib.

Use ONE authoritative local SQLite file. Authenticate and authorize the caller
before every operation. Verify any settlement independently before admission.
No network, payment, external execution, timed unlock, deletion or retry here.
See docs/HANDOFF_RECOVERY.md for trust assumptions and integration boundaries.
"""
from contextlib import closing, contextmanager
from hashlib import sha256
import os
from pathlib import Path
import secrets
import sqlite3


MAX_RESULT = 1024 * 1024


class Hold(Exception):
    """Stop. Missing storage or a conflict never authorizes a new effect."""


def _hash(value):
    if type(value) is not bytes or not value:
        raise Hold("nonempty bytes required")
    return sha256(value).digest()


def _binding(request_sha256):
    if (type(request_sha256) is not str or len(request_sha256) != 64
            or any(c not in "0123456789abcdef" for c in request_sha256)):
        raise Hold("expected lowercase SHA-256")
    return bytes.fromhex(request_sha256)


def _event_id(event):
    """One independently verified EVM transfer log. Normalize before hashing."""
    if event is None:
        return None
    if type(event) is not tuple or len(event) != 3:
        raise Hold("expected chain id, transaction bytes and log index")
    chain, tx, index = event
    if (type(chain) is not int or not 0 < chain < 2**256
            or type(tx) is not bytes or len(tx) != 32
            or type(index) is not int or not 0 <= index < 2**256):
        raise Hold("invalid event reference")
    return _hash(chain.to_bytes(32, "big") + tx + index.to_bytes(32, "big"))


class HandoffJournal:
    """One job per authenticated principal and stable caller-generated key."""

    @staticmethod
    def create(path):
        """Provision once in a private local directory. Pin the ID separately."""
        path = Path(path).absolute()
        os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        identity = secrets.token_hex(32)
        with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as db, db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE handoff (identity TEXT PRIMARY KEY)")
            db.execute("INSERT INTO handoff VALUES (?)", (identity,))
            db.execute("""CREATE TABLE jobs (
                principal BLOB NOT NULL, operation BLOB NOT NULL, binding BLOB NOT NULL,
                task TEXT UNIQUE, event BLOB UNIQUE, owner BLOB, result BLOB, digest BLOB,
                PRIMARY KEY(principal, operation),
                CHECK ((result IS NULL) = (digest IS NULL)),
                CHECK (result IS NULL OR owner IS NOT NULL),
                CHECK (task IS NOT NULL OR (owner IS NULL AND event IS NULL))
            )""")
        return identity

    def __init__(self, path, identity):
        self.uri = Path(path).absolute().as_uri() + "?mode=rw"
        self.identity = identity

    @contextmanager
    def _transaction(self, write):
        try:
            with closing(sqlite3.connect(self.uri, uri=True)) as db, db:
                db.execute("PRAGMA synchronous=FULL")
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                if db.execute("SELECT identity FROM handoff").fetchall() != [(self.identity,)]:
                    raise Hold("wrong handoff journal")
                yield db
        except sqlite3.Error as exc:
            raise Hold("journal unavailable or conflicting operation") from exc

    @staticmethod
    def _read(db, key, binding):
        row = db.execute("SELECT binding, task, owner, digest FROM jobs "
                         "WHERE principal=? AND operation=?", key).fetchone()
        if row is None:
            return {"state": "unknown"}
        bound, task, owner, digest = row
        if task is None:
            return {"state": "closed_before_admission"}
        if binding != bound:
            return {"state": "request_conflict", "task_id": task,
                    "bound_sha256": bound.hex(), "presented_sha256": binding.hex()}
        result = {"state": "queued", "task_id": task, "bound_sha256": bound.hex()}
        if owner is not None:
            result["state"] = "started_outcome_unknown"
        if digest is not None:
            result.update(state="stored", result_sha256=digest.hex())
        return result

    def lookup(self, principal, operation, request):
        """Resolve the original key without a task ID. Absence is inconclusive."""
        return self.lookup_digest(principal, operation, _hash(request).hex())

    def lookup_digest(self, principal, operation, request_sha256):
        """Status-only lookup using a retained fingerprint. Authenticate first."""
        with self._transaction(False) as db:
            return self._read(db, (_hash(principal), _hash(operation)), _binding(request_sha256))

    def admit(self, principal, operation, request, *, verified_event=None):
        """Register a job only. Repeated admissions never dispatch work.

        For a paid job always require the same independently verified event
        (chain ID, 32-byte transaction hash, log index). None is for free jobs.
        """
        key = (_hash(principal), _hash(operation))
        binding, event = _hash(request), _event_id(verified_event)
        with self._transaction(True) as db:
            current = self._read(db, key, binding)
            if current["state"] in ("request_conflict", "closed_before_admission"):
                return current
            if current["state"] != "unknown":
                prior = db.execute("SELECT event FROM jobs WHERE principal=? AND operation=?",
                                   key).fetchone()[0]
                if prior != event:
                    return {"state": "event_conflict"}
                return current
            if event is not None and db.execute(
                    "SELECT 1 FROM jobs WHERE event=?", (event,)).fetchone():
                # Do not expose the other order, its owner, task or digest.
                return {"state": "event_conflict"}
            db.execute("INSERT INTO jobs(principal, operation, binding, task, event) "
                       "VALUES (?,?,?,?,?)", (*key, binding, secrets.token_hex(16), event))
            return self._read(db, key, binding)

    def close_if_absent(self, principal, operation, request):
        """Authorized, irreversible local close. Never cancel an admitted job.

        The marker and every admission compete at the same uniqueness constraint.
        A close blocks all late arrivals for this principal and key in this file.
        """
        key = (_hash(principal), _hash(operation))
        binding = _hash(request)
        with self._transaction(True) as db:
            db.execute("INSERT INTO jobs(principal, operation, binding) VALUES (?,?,?) "
                       "ON CONFLICT(principal, operation) DO NOTHING", (*key, binding))
            return self._read(db, key, binding)

    def start(self, principal, operation, request):
        """One local worker wins. Keep its return value private for finish()."""
        ticket = secrets.token_bytes(32)
        with self._transaction(True) as db:
            changed = db.execute("UPDATE jobs SET owner=? WHERE principal=? AND operation=? "
                                 "AND binding=? AND task IS NOT NULL AND owner IS NULL",
                                 (_hash(ticket), _hash(principal), _hash(operation), _hash(request)))
            if changed.rowcount != 1:
                raise Hold("no unclaimed matching job")
        return ticket

    def finish(self, principal, operation, request, ticket, result):
        """Store exact private bytes locally. Encrypt sensitive material first."""
        if type(result) is not bytes or not 0 < len(result) <= MAX_RESULT:
            raise Hold("result must be 1 byte to 1 MiB")
        key = (_hash(principal), _hash(operation))
        binding, digest = _hash(request), _hash(result)
        with self._transaction(True) as db:
            changed = db.execute("UPDATE jobs SET result=?,digest=? WHERE principal=? "
                                 "AND operation=? AND binding=? AND owner=? "
                                 "AND (digest IS NULL OR (digest=? AND result=?))",
                                 (result, digest, *key, binding, _hash(ticket), digest, result))
            if changed.rowcount != 1:
                raise Hold("no matching owner or result")
            return self._read(db, key, binding)

    def original(self, principal, operation, request):
        """Return the exact stored bytes only to an already authorized caller."""
        return self.original_by_digest(principal, operation, _hash(request).hex())

    def original_by_digest(self, principal, operation, request_sha256):
        """As original(), with a retained fingerprint. A digest is never a credential."""
        with self._transaction(False) as db:
            row = db.execute("SELECT result,digest FROM jobs WHERE principal=? AND operation=? "
                             "AND binding=? AND digest IS NOT NULL",
                             (_hash(principal), _hash(operation), _binding(request_sha256))).fetchone()
            if row is None or _hash(row[0]) != row[1]:
                raise Hold("missing or inconsistent original")
            return row[0]


def rehearsal():
    """Offline synthetic example. Uses a disposable local database and no credentials."""
    from tempfile import TemporaryDirectory

    principal, operation = b"test-buyer", b"test-operation"
    original, changed, output = b"report:daily", b"report:weekly", b"sample-output"
    args = principal, operation, original
    fake_event = (8453, b"\x11" * 32, 0)
    with TemporaryDirectory() as temp:
        path = Path(temp) / "demo.sqlite"
        pin = HandoffJournal.create(path)
        receiver = HandoffJournal(path, pin)
        initial = receiver.admit(*args, verified_event=fake_event)
        ticket = receiver.start(*args)
        in_flight = receiver.lookup(*args)
        receiver.finish(*args, ticket, output)
        # Simulated lost reply. The next worker knows no server task ID.
        other = HandoffJournal(path, pin)
        found = other.lookup_digest(principal, operation, sha256(original).hexdigest())
        retrieved = other.original_by_digest(principal, operation, sha256(original).hexdigest())
        refusal = other.admit(principal, operation, changed, verified_event=fake_event)
        duplicate = other.admit(principal, b"second-order", original, verified_event=fake_event)
        late = (principal, b"late", original)
        missed = other.lookup(*late)
        marker = other.close_if_absent(*late)
        blocked = other.admit(*late)
        # The trace is portable. Replace the sole random task identifier with a local alias.
        for receipt in (initial, in_flight, found, refusal):
            if receipt["task_id"] != found["task_id"]:
                raise Hold("unexpected task identity")
        for receipt in (initial, in_flight, found, refusal):
            receipt["task_id"] = "task-A"
        return {
            "synthetic": True, "task_ids": "batch-local aliases",
            "hash_input": "Exact UTF-8 string value, no quotes or trailing newline.",
            "original": original.decode(), "changed": changed.decode(),
            "admitted": initial, "before_finish": in_flight,
            "after_lost_reply": found, "recovered_bytes_utf8": retrieved.decode(),
            "changed_request": refusal, "second_order_same_event": duplicate,
            "before_late_arrival": missed, "explicit_close": marker, "late_arrival": blocked,
        }
