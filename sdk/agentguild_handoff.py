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


def _id(kind, *values):
    # Every component after the domain tag is fixed-width lowercase hex.
    return sha256("\n".join(("agent-guild/handoff-" + kind + "/v1", *values)).encode("ascii")).hexdigest()


def _receipt(key, task, bound, *, presented=None, result=None):
    binding_id = _id("binding", key[0].hex(), key[1].hex(), task, bound.hex())
    row = {"task_id": task, "binding_receipt_id": binding_id, "bound_sha256": bound.hex()}
    if presented is not None:
        row.update(state="request_conflict", presented_sha256=presented.hex(),
                   conflict_id=_id("conflict", binding_id, presented.hex()))
    elif result is not None:
        row.update(state="stored", result_sha256=result.hex(),
                   result_receipt_id=_id("result", binding_id, result.hex()))
    return row


def _check_receipt(receipt, pinned_binding, principal, operation, original, **evidence):
    if type(receipt) is not dict:
        raise Hold("expected receipt")
    task = receipt.get("task_id")
    if (type(task) is not str or len(task) != 32
            or any(c not in "0123456789abcdef" for c in task)):
        raise Hold("invalid task ID")
    key = _hash(principal), _hash(operation)
    expected = _receipt(key, task, _hash(original), **evidence)
    if (_binding(pinned_binding).hex() != expected["binding_receipt_id"]
            or receipt != expected):
        raise Hold("receipt inconsistent with pinned binding or supplied bytes")
    return True


def pin_admission(receipt, *, principal, operation, original):
    """Check an authenticated initial response against local bytes and retain its ID.

    A pin taken from the contested record itself establishes no independent history.
    """
    if type(receipt) is not dict or receipt.get("state") != "queued":
        raise Hold("expected initial queued receipt")
    pin = receipt.get("binding_receipt_id")
    _check_receipt({k: v for k, v in receipt.items() if k != "state"}, pin,
                   principal, operation, original)
    return pin


def verify_conflict(receipt, *, pinned_binding, principal, operation, original, presented):
    """Check a disputed request locally. Pin from a separate authenticated record.

    True means internal consistency only. This cannot attest the sender, establish
    chronology, or prove that a write was attempted or prevented.
    """
    if _hash(original) == _hash(presented):
        raise Hold("same request cannot establish a conflict")
    return _check_receipt(receipt, pinned_binding, principal, operation, original,
                          presented=_hash(presented))


def verify_result(receipt, *, pinned_binding, principal, operation, original, result,
                  pinned_result=None):
    """Check the binding and stored bytes. Separately authenticate and check the product."""
    if type(result) is not bytes or not 0 < len(result) <= MAX_RESULT:
        raise Hold("invalid result length")
    if pinned_result is not None and (type(receipt) is not dict or
            _binding(pinned_result).hex() != receipt.get("result_receipt_id")):
        raise Hold("result changed since the retained receipt")
    return _check_receipt(receipt, pinned_binding, principal, operation, original,
                          result=_hash(result))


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


def _allocation(binding, event):
    if event is None:
        raise Hold("a free job has no transfer allocation")
    return _id("allocation", _binding(binding).hex(), event.hex())


def compare_event_reuse(*, admission, pinned_binding, pinned_allocation, principal, operation,
                        original, other_operation, other_request, proposed_event):
    """Check locally for reuse of a previously allocated transfer under a second key.

    Only compare orders within the same authenticated account. The receiver retains
    the two pins separately at original admission. A match always means hold.
    Failure to demonstrate this specific collision NEVER means free to proceed.
    No statement about a submission, refusal, payment validity or event finality.
    """
    pin = pin_admission(admission, principal=principal, operation=operation, original=original)
    if pin != _binding(pinned_binding).hex() or _hash(operation) == _hash(other_operation):
        raise Hold("need the first binding and a different operation key")
    allocation = _allocation(pin, _event_id(proposed_event))
    if allocation != _binding(pinned_allocation).hex():
        raise Hold("allocation mismatch or different event")
    return {
        "decision": "hold_event_reuse",
        "comparison_id": _id("event-reuse", allocation, _hash(principal).hex(),
                             _hash(other_operation).hex(), _hash(other_request).hex()),
    }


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
            return _receipt(key, task, bound, presented=binding)
        result = _receipt(key, task, bound, result=digest)
        if digest is not None:
            return result
        result["state"] = "started_outcome_unknown" if owner is not None else "queued"
        return result

    @staticmethod
    def _new_task_id():
        return secrets.token_hex(16)

    def lookup(self, principal, operation, request):
        """Resolve the original key without a task ID. Absence is inconclusive."""
        return self.lookup_digest(principal, operation, _hash(request).hex())

    def lookup_digest(self, principal, operation, request_sha256):
        """Status-only lookup using a retained fingerprint. Authenticate first."""
        with self._transaction(False) as db:
            return self._read(db, (_hash(principal), _hash(operation)), _binding(request_sha256))

    def pin_allocation(self, principal, operation, request, *, pinned_binding, verified_event):
        """Local, private, read-only. Pin a verified event to an existing order.

        Never expose this as a public event lookup. The scope is one authenticated
        caller and its exact operation, request, retained admission and event.
        """
        key = _hash(principal), _hash(operation)
        bound, event = _hash(request), _event_id(verified_event)
        pin = _binding(pinned_binding).hex()
        with self._transaction(False) as db:
            row = db.execute("SELECT task FROM jobs WHERE principal=? AND operation=? "
                             "AND binding=? AND event=? AND task IS NOT NULL",
                             (*key, bound, event)).fetchone()
            if row is None or _receipt(key, row[0], bound)["binding_receipt_id"] != pin:
                raise Hold("no matching allocation under this binding")
            return _allocation(pin, event)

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
                       "VALUES (?,?,?,?,?)", (*key, binding, self._new_task_id(), event))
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


def rehearsal(*, event_check=False):
    """Offline synthetic example. Uses a disposable local database and no credentials."""
    from tempfile import TemporaryDirectory

    class ExampleReceiver(HandoffJournal):
        # Exactly one admitted job in a disposable file. The receiver really
        # stores this test ID. No production path or caller gets to select it.
        @staticmethod
        def _new_task_id():
            return sha256(b"agent-guild/example-task/v1").hexdigest()[:32]

    def request(period):
        return {"method": "report", "period": period}

    def wire(body):
        return (body["method"] + ":" + body["period"]).encode("utf-8")

    def inputs(body):
        return {"caller_utf8": principal.decode(), "operation_key_utf8": operation.decode(),
                "fields": body, "request_utf8": wire(body).decode()}

    principal, operation = b"test-buyer", b"test-operation"
    daily, weekly = request("daily"), request("weekly")
    original, changed, output = wire(daily), wire(weekly), b"sample-output"
    args = principal, operation, original
    fake_event = (8453, b"\x11" * 32, 0)
    with TemporaryDirectory() as temp:
        path = Path(temp) / "demo.sqlite"
        pin = HandoffJournal.create(path)
        receiver = ExampleReceiver(path, pin)
        initial = receiver.admit(*args, verified_event=fake_event)
        pinned = pin_admission(initial, principal=principal, operation=operation, original=original)
        allocation = receiver.pin_allocation(*args, pinned_binding=pinned, verified_event=fake_event)
        ticket = receiver.start(*args)
        in_flight = receiver.lookup(*args)
        receiver.finish(*args, ticket, output)
        # Simulated lost reply. The next worker knows no server task ID.
        other = HandoffJournal(path, pin)
        found = other.lookup_digest(principal, operation, sha256(original).hexdigest())
        retrieved = other.original_by_digest(principal, operation, sha256(original).hexdigest())
        refusal = other.admit(principal, operation, changed, verified_event=fake_event)
        checks = dict(principal=principal, operation=operation, original=original, pinned_binding=pinned)
        verify_conflict(refusal, presented=changed, **checks)
        verify_result(found, result=retrieved, **checks)
        controls = {
            "other_caller": other.lookup(b"other-buyer", operation, changed),
            "other_key": other.lookup(principal, b"other-operation", changed),
            "same_request": other.admit(*args, verified_event=fake_event),
        }
        second = b"second-order"
        compare = dict(admission=initial, pinned_binding=pinned, pinned_allocation=allocation,
                       principal=principal, operation=operation, original=original,
                       other_operation=second, other_request=original)
        comparison = compare_event_reuse(**compare, proposed_event=fake_event)
        duplicate = other.admit(principal, second, original, verified_event=fake_event)
        if event_check:
            if duplicate != {"state": "event_conflict"}:
                raise Hold("unexpected synthetic admission")
            changed_log = (*fake_event[:2], 1)
            try:
                compare_event_reuse(**compare, proposed_event=changed_log)
            except Hold:
                pass
            else:
                raise Hold("different log was treated as the same transfer")
            event_fields = dict(chain_id=fake_event[0], transaction_hex=fake_event[1].hex(),
                                log_index=fake_event[2])
            return {
                "contract": "agent-guild/handoff-event-check/v1",
                "synthetic": True, "cost_credits": 0,
                "authorizes_payment": False, "authorizes_replay": False,
                "example_sha256": "4a39aa9cf95fd891a1b5744493d24949cb1deccccca03e53c8644042e0b2dc18",
                "first": dict(inputs(daily), admission=initial, event=event_fields),
                "second": dict(inputs(daily), operation_key_utf8=second.decode(), event=dict(event_fields)),
                "allocation_id": allocation, "comparison": comparison,
                "control": {"changed_event": dict(event_fields, log_index=1),
                            "same_allocation": False, "decision": "hold_inconclusive"},
                "observed_in_rehearsal": {"response": duplicate,
                    "second_lookup": other.lookup(principal, second, original)},
                "verification": {
                    "rule": "Verify the first admission against the saved example. Same caller, "
                            "different keys. Recompute the allocation using each event. Both must "
                            "match the first pin. A changed log index breaks this comparison.",
                    "hash": "H is lowercase hex SHA-256. Strings use UTF-8. Join ID fields with a "
                            "single LF byte and no final LF. The event input is binary, not text.",
                    "event": "H(uint256_be(chain_id) || 32 decoded transaction bytes || uint256_be(log_index))",
                    "allocation_id": ["agent-guild/handoff-allocation/v1", "binding_receipt_id", "event"],
                    "comparison_id": ["agent-guild/handoff-event-reuse/v1", "allocation_id",
                                      "H(second.caller_utf8)", "H(second.operation_key_utf8)",
                                      "H(second.request_utf8)"],
                    "scope": "Synthetic comparison only. No proof of refusal, execution, payment, "
                             "delivery or external activity. Keep real events and pins private.",
                },
            }
        late = (principal, b"late", original)
        missed = other.lookup(*late)
        marker = other.close_if_absent(*late)
        blocked = other.admit(*late)
        for receipt in (initial, in_flight, found, refusal):
            if receipt["task_id"] != found["task_id"] or receipt["binding_receipt_id"] != pinned:
                raise Hold("unexpected task identity")
        return {
            "synthetic": True, "task_ids": "Fixed synthetic receiver-issued task ID stored in SQLite.",
            "hash_input": "Exact UTF-8 string value, no quotes or trailing newline.",
            "inputs": {"admitted": inputs(daily), "changed_request": inputs(weekly),
                       "after_lost_reply": inputs(daily)},
            "verification": {
                "scope": "Synthetic inputs only. Receipt IDs check consistency. No signature or "
                         "proof of execution, nonexecution, settlement or delivery.",
                "request_bytes": "The entire request is UTF-8(method + ':' + period). "
                                 "No other fields, quotes or newline. Compare the exact bytes.",
                "compared_fields": ["caller_utf8", "operation_key_utf8", "method", "period"],
                "changed_fields": ["period"],
                "rule": "Match the same caller and operation key and pinned admission receipt. "
                        "Different request hashes under that binding yield request_conflict. "
                        "A different caller or key is a different lookup.",
                "result_bytes": "Exact UTF-8 value of recovered_bytes_utf8, no quotes or newline.",
                "hash": "H(x) is lowercase hex SHA-256 of the UTF-8 string x. Join each list with "
                        "one LF byte between fields, no final newline, then apply H. "
                        "Use the original admission binding_receipt_id for each subsequent row.",
                "binding_receipt_id": ["agent-guild/handoff-binding/v1", "H(caller_utf8)",
                                       "H(operation_key_utf8)", "task_id", "bound_sha256"],
                "conflict_id": ["agent-guild/handoff-conflict/v1", "binding_receipt_id", "presented_sha256"],
                "result_receipt_id": ["agent-guild/handoff-result/v1", "binding_receipt_id", "result_sha256"],
            },
            "controls": controls,
            "original": original.decode(), "changed": changed.decode(),
            "admitted": initial, "before_finish": in_flight,
            "after_lost_reply": found, "recovered_bytes_utf8": retrieved.decode(),
            "changed_request": refusal, "second_order_same_event": duplicate,
            "before_late_arrival": missed, "explicit_close": marker, "late_arrival": blocked,
        }
