"""Local, single-host x402 purchase journal. Python 3.10+, standard library.

All workers MUST pin one ID and use the same trusted local SQLite file. The
caller supplies stable intent IDs, exact request bytes, approved terms, an
independently policy-checked issuer and a private, durable write-once vault.
No network, wallet, logging, automatic retry, lease expiry or reset path here.
"""
from contextlib import closing, contextmanager
from hashlib import sha256
import os
from pathlib import Path
import secrets
import sqlite3


class Hold(Exception):
    """Stop the purchase. An error is never permission to create a new payment."""


def _digest(data):
    if type(data) is not bytes or not data:
        raise Hold("nonempty bytes required")
    return sha256(data).digest()


def _keys(intent, request, terms):
    return _digest(intent), _digest(_digest(request) + _digest(terms))


class PurchaseJournal:
    @staticmethod
    def create(path):
        """Provision ONCE in a private directory. Store the returned ID separately."""
        path = Path(path).absolute()
        os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        identity = secrets.token_hex(32)
        with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as db, db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE journal (id TEXT PRIMARY KEY)")
            db.execute("INSERT INTO journal VALUES (?)", (identity,))
            db.execute("CREATE TABLE purchases (intent BLOB PRIMARY KEY, binding BLOB NOT NULL, "
                       "original BLOB UNIQUE, complete INTEGER NOT NULL DEFAULT 0)")
        return identity

    def __init__(self, path, identity):
        self.uri = Path(path).absolute().as_uri() + "?mode=rw"
        self.identity = identity

    @contextmanager
    def _transaction(self):
        try:
            with closing(sqlite3.connect(self.uri, uri=True)) as db, db:
                db.execute("PRAGMA synchronous=FULL")
                db.execute("BEGIN IMMEDIATE")
                if db.execute("SELECT id FROM journal").fetchall() != [(self.identity,)]:
                    raise Hold("wrong journal")
                yield db
        except sqlite3.Error as exc:
            raise Hold("journal unavailable or conflicting payment") from exc

    async def prepare(self, intent, request, terms, *, issue, persist):
        """Invoke async issue() at most once per intent. It must NOT transmit.

        persist(original_bytes) must durably save the exact payment header in
        the caller's private store or raise. Send only the returned bytes via
        a plain transport with redirects and automatic payment disabled.
        """
        key, binding = _keys(intent, request, terms)
        with self._transaction() as db:
            row = db.execute("INSERT INTO purchases(intent,binding) VALUES (?,?) "
                             "ON CONFLICT(intent) DO NOTHING", (key, binding))
            if row.rowcount != 1:
                raise Hold("already claimed")
        # The claim has committed. Even a crash before issue() leaves it closed.
        original = await issue()
        fingerprint = _digest(original)
        await persist(original)
        with self._transaction() as db:
            row = db.execute("UPDATE purchases SET original=? WHERE intent=? AND binding=? "
                             "AND original IS NULL AND complete=0", (fingerprint, key, binding))
            if row.rowcount != 1:
                raise Hold("original not bound")
        return original

    def _check(self, db, intent, request, terms, original):
        key, binding = _keys(intent, request, terms)
        row = db.execute("SELECT binding, original, complete FROM purchases WHERE intent=?",
                         (key,)).fetchone()
        if row != (binding, _digest(original), 0):
            raise Hold("missing, changed or completed purchase")
        return key

    def original_only(self, intent, request, terms, original, *, seller_replay_verified=False):
        """Compare local bytes only. Sending can still settle the initial charge.

        Use only with verified seller idempotency, the original destination,
        unchanged authority, and a single recovery worker. No proof of payment.
        """
        if seller_replay_verified is not True:
            raise Hold("seller replay contract required")
        with self._transaction() as db:
            self._check(db, intent, request, terms, original)
        return original

    def finish(self, intent, request, terms, original):
        """Close after independently verifying the result. Never reopen the intent."""
        with self._transaction() as db:
            key = self._check(db, intent, request, terms, original)
            db.execute("UPDATE purchases SET complete=1 WHERE intent=?", (key,))
