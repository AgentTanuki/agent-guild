"""Single-host memory for already verified payout manifests. Python 3.10+.

One private file per paying identity. Every cooperating worker pins its ID.
This module has no resolver, verifier, signing, sending or payment authority.
"""
from contextlib import closing, contextmanager
from dataclasses import dataclass
import os
from pathlib import Path
import re
import secrets
import sqlite3

_LIMIT = (1 << 53) - 1
_HEX = re.compile("[0-9a-f]{64}")
_LABEL = re.compile("[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


class Hold(Exception):
    """Stop processing and preserve the original order."""


def _sequence(n):
    if type(n) is not int or not 0 <= n <= _LIMIT:
        raise Hold("invalid sequence")
    return n


def _hex(h):
    if type(h) is not str or not _HEX.fullmatch(h):
        raise Hold("expected a lowercase SHA-256 digest or a file identifier")
    return h


def _origin(value):
    # Accept an already canonical HTTPS origin from the caller's URL parser.
    # Reject ambiguous forms instead of creating an independent second history.
    if type(value) is not str or len(value) > 267 or not value.startswith("https://"):
        raise Hold("canonical HTTPS origin required")
    host, delim, port = value[8:].partition(":")
    labels = host.split(".")
    if (len(host) > 253 or len(labels) < 2 or not all(_LABEL.fullmatch(x) for x in labels)
            or any(x.startswith("xn--") for x in labels)
            or not re.fullmatch("[a-z]{2,63}", labels[-1])):
        raise Hold("only lowercase ASCII DNS names supported")
    if delim and (not re.fullmatch("[1-9][0-9]{0,4}", port)
                  or port == "443" or int(port) > 65535):
        raise Hold("invalid or default port")
    return value


@dataclass(frozen=True)
class Revision:
    """Canonical fetched origin and SHA-256 of the verified canonical signed object."""
    origin: str
    sequence: int
    digest: str

    def __post_init__(self):
        _origin(self.origin)
        _sequence(self.sequence)
        _hex(self.digest)


def _check(item):
    if type(item) is not Revision:
        raise Hold("verified revision required")
    item.__post_init__()


class PayoutHistory:
    """Every operation opens the existing file. Provision once in private storage."""

    @staticmethod
    def create(path):
        path = Path(path).absolute()
        try:
            os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
            pin = secrets.token_hex(32)
            with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as db, db:
                db.execute("PRAGMA synchronous=FULL")
                db.execute("BEGIN IMMEDIATE")
                db.execute("CREATE TABLE identity (id TEXT PRIMARY KEY NOT NULL)")
                db.execute("INSERT INTO identity VALUES (?)", (pin,))
                db.execute("CREATE TABLE latest (origin TEXT PRIMARY KEY NOT NULL, "
                           "seq INTEGER NOT NULL, digest TEXT NOT NULL, clash INTEGER NOT NULL)")
            return pin
        except (OSError, sqlite3.Error) as exc:
            raise Hold("cannot provision a new history") from exc

    def __init__(self, path, pin):
        self._uri = Path(path).absolute().as_uri() + "?mode=rw"
        self._pin = _hex(pin)

    @contextmanager
    def _locked(self, write):
        try:
            with closing(sqlite3.connect(self._uri, uri=True, timeout=1)) as db, db:
                db.execute("PRAGMA synchronous=FULL")
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                if db.execute("SELECT id FROM identity").fetchall() != [(self._pin,)]:
                    raise Hold("unexpected history")
                yield db
        except sqlite3.Error as exc:
            raise Hold("unavailable or invalid history") from exc

    @staticmethod
    def _last(db, origin):
        row = db.execute("SELECT seq,digest,clash FROM latest WHERE origin=?",
                         (_origin(origin),)).fetchone()
        if row is None:
            return None, False
        seq, digest, clash = row
        if type(clash) is not int or clash not in (0, 1):
            raise Hold("invalid conflict flag")
        return Revision(origin, seq, digest), bool(clash)

    def highest(self, origin):
        """Return a sequence for the caller's verifier or None on a cold start."""
        with self._locked(False) as db:
            prior, clash = self._last(db, origin)
            if clash:
                raise Hold("conflicting manifests")
            return prior.sequence if prior is not None else None

    def remember_verified(self, item):
        """Only for authenticated revisions passing all upstream sequence checks.

        Call even if this request's particular payee was excluded. Do not call
        for an unverified body. A failure elsewhere cannot erase prior state.
        """
        _check(item)
        with self._locked(True) as db:
            prior, clash = self._last(db, item.origin)
            if clash:
                raise Hold("conflicting manifests")
            if prior is None or item.sequence > prior.sequence:
                db.execute("INSERT OR REPLACE INTO latest VALUES (?,?,?,0)",
                           (item.origin, item.sequence, item.digest))
            elif item.sequence < prior.sequence:
                raise Hold("older revision")
            elif item.digest != prior.digest:
                db.execute("UPDATE latest SET clash=1 WHERE origin=?", (item.origin,))
                clash = True
        # A raised exception inside the transaction would lose this observation.
        if clash:
            raise Hold("conflicting manifests")

    @contextmanager
    def at_handoff(self, item):
        """Keep a local decision inside the block. No transferable permission.

        remember_verified() must commit first. Do no I/O, awaits or callbacks
        inside the block. Stop on any exception including one on exit.
        """
        _check(item)
        with self._locked(True) as db:
            prior, clash = self._last(db, item.origin)
            if clash or prior != item:
                raise Hold("missing, conflicting or superseded revision")
            yield
