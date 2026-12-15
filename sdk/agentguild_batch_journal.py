"""Record signed Base USDC item links once across local workers.

Use one trusted, durable SQLite file for one operator key. All independent
input checks required by agentguild_batch_receipts.compare still apply.
Records observations, never funds, delivery state or spending authority.
"""
from contextlib import closing
from hashlib import sha256
import os
from pathlib import Path
import secrets
import sqlite3

from agentguild_batch_receipts import Hold, _DENY, _need, compare


def _digest(kind, *fields):
    # These fields have already passed the strict hex or integer grammar.
    return sha256(("ag/batch-book/v1/"+kind+"/"+"/".join(map(str, fields))).encode("ascii")).digest()


def _key(authority):
    _need(type(authority) is bytes and len(authority) == 32 and
          authority not in (bytes(32), b"\x01"+bytes(31)), "pinned_key_required")
    return sha256(authority).digest()


class BatchJournal:
    """Only the first observation of identical signed evidence is new.

    The journal must not be recreated after loss, restored out of date,
    cloned for independent writes, or opened on an unreliable shared drive.
    Its identity detects an accidental switch, not tampering or rollback.
    """
    @staticmethod
    def create(path, *, authority):
        p = Path(path).absolute()
        fingerprint = _key(authority)
        identity = secrets.token_hex(32)
        os.close(os.open(p, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        with closing(sqlite3.connect(p.as_uri()+"?mode=rw", uri=True)) as db, db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE book(id TEXT PRIMARY KEY, pin BLOB NOT NULL)")
            db.execute("INSERT INTO book VALUES (?,?)", (identity, fingerprint))
            db.execute("CREATE TABLE links(k BLOB PRIMARY KEY, binding BLOB NOT NULL)")
        return identity

    def __init__(self, path, identity, *, authority):
        _need(type(identity) is str and len(identity) == 64, "journal_identity")
        self._uri = Path(path).absolute().as_uri()+"?mode=rw"
        self._identity = identity
        self._authority = authority
        self._pin = _key(authority)

    @staticmethod
    def _observe(db, key, binding):
        row = db.execute("SELECT binding FROM links WHERE k=?", (key,)).fetchone()
        if row:
            _need(binding is not None, "prior_link_missing_from_input")
            _need(row[0] == binding, "conflicting_evidence")
            return False
        if binding is not None:
            db.execute("INSERT INTO links(k,binding) VALUES (?,?)", (key, binding))
            return True
        return None

    def record(self, snapshot, statements):
        """Verify then record in a single writer transaction. Do not mutate inputs.

        Send statements for all previously linked items and events that are
        in this snapshot too. An incomplete or contradictory repeat holds
        the whole observation. A hold adds no new entries.
        """
        result = compare(snapshot, statements, authority=self._authority)
        if result["state"] == "hold":
            return result
        proofs = {(p["tx"], p["index"]): p for p in result["linked"]}
        fresh = []
        try:
            with closing(sqlite3.connect(self._uri, uri=True)) as db, db:
                db.execute("PRAGMA synchronous=FULL")
                db.execute("BEGIN IMMEDIATE")
                _need(db.execute("SELECT id,pin FROM book").fetchall() == [(self._identity, self._pin)],
                      "journal_mismatch")
                for t in result["tickets_open"]:
                    self._observe(db, _digest("ticket", t), None)
                for e in snapshot["events"]:
                    tx, block, i = e["tx"], e["block"], e["index"]
                    proof = proofs.get((tx, i))
                    # A transaction has a single block, even if it pays many recipients.
                    tx_key = _digest("tx", tx)
                    if proof:
                        self._observe(db, tx_key, _digest("block", block))
                    else:
                        existing = db.execute("SELECT binding FROM links WHERE k=?", (tx_key,)).fetchone()
                        _need(not existing or existing[0] == _digest("block", block), "conflicting_evidence")
                    binding = bytes.fromhex(proof["statement_sha256"]) if proof else None
                    changed = self._observe(db, _digest("position", block, i), binding)
                    _need(self._observe(db, _digest("event", tx, i), binding) == changed, "inconsistent_journal")
                    if proof:
                        for t in proof["tickets"]:
                            _need(self._observe(db, _digest("ticket", t), binding) == changed,
                                  "inconsistent_journal")
                        if changed:
                            fresh.append(proof["statement_sha256"])
            return dict(**result, new_statements=sorted(fresh), previous_statements=len(proofs)-len(fresh))
        except Hold as exc:
            return dict(state="hold", reason=str(exc), **_DENY)
        except sqlite3.Error:
            return dict(state="hold", reason="journal_unavailable", **_DENY)
