"""Hash one HTTP response in the caller's existing read path. Python 3.10+.

No I/O, body storage, HTTP client, payment, retry, timer or publication.
One ordered producer per recorder. The caller supplies transport completion.
See docs/RESPONSE_OBSERVATION.md before using the data.
"""
from datetime import datetime
from hashlib import sha256
import re

_MAX = 2**53 - 1
_TIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z")
_PHASES = ("unpaid", "paid_response", "lookup")
_SCOPES = ("before_content_decoding", "after_content_decoding")


def _valid(ok):
    if not ok:
        raise ValueError("invalid observation")


def _count(n):
    return type(n) is int and 0 <= n <= _MAX


class Observation:
    """One single-use, local digest. Feed once per chunk in order, then finish.

    `expected_bytes` must refer to the exact representation being hashed.
    A read error, incomplete decode, timeout or cancellation implies
    `transport_complete=False`. The default hash budget is 8 MiB per response.
    """
    __slots__ = ("_phase", "_at", "_status", "_scope", "_expected", "_budget",
                 "_hash", "_seen", "_reason", "_closed", "_digest")

    def __init__(self, *, phase, at, status, scope, expected_bytes=None, budget=8 * 1024 * 1024):
        _valid(type(phase) is str and phase in _PHASES)
        _valid(type(scope) is str and scope in _SCOPES)
        _valid(type(status) is int and 200 <= status <= 599)
        _valid(type(at) is str and _TIME.fullmatch(at))
        try:
            datetime.fromisoformat(at[:-1] + "+00:00")
        except ValueError:
            raise ValueError("invalid observation") from None
        _valid(expected_bytes is None or _count(expected_bytes))
        _valid(_count(budget) and budget > 0)
        self._phase, self._at, self._status, self._scope = phase, at, status, scope
        self._expected, self._budget, self._seen = expected_bytes, budget, 0
        self._hash, self._reason, self._digest, self._closed = sha256(), None, None, False
        if expected_bytes is not None and expected_bytes > budget:
            self._discard("hash_budget")

    def _discard(self, reason):
        self._hash = None
        self._reason = self._reason or reason

    def update(self, chunk):
        """Observe bytes already being consumed. Never truncate the application's stream."""
        _valid(not self._closed)
        if type(chunk) is not bytes:
            self._discard("invalid_bytes")
            self._seen = None
            raise ValueError("invalid observation")
        if self._seen is None:
            return
        self._seen += len(chunk)
        if self._seen > _MAX:
            self._seen = None
            self._discard("size_overflow")
        elif self._seen > self._budget:
            self._discard("hash_budget")
        elif self._hash is not None:
            self._hash.update(chunk)

    def finish(self, *, transport_complete):
        """Seal once. Incomplete responses have no digest, even if all expected bytes arrived."""
        _valid(not self._closed)
        self._closed = True
        if type(transport_complete) is not bool:
            self._discard("unknown_completion")
            raise ValueError("invalid observation")
        if not transport_complete:
            self._discard("interrupted")
        if self._expected is not None and self._seen != self._expected:
            self._discard("length_mismatch")
        if self._hash is not None:
            self._digest = self._hash.hexdigest()
            self._hash = None
        return self.record()

    def _fields(self):
        return dict(at=self._at, status=self._status, bytes=self._seen,
                    sha256=self._digest, scope=self._scope if self._digest else "incomplete")

    def record(self):
        """Private diagnostic copy. A closed recorder can be read more than once."""
        _valid(self._closed)
        return dict(contract="agent-guild/http-observation/v1", phase=self._phase,
                    http=self._fields(), reason=self._reason, representation=self._scope,
                    authorizes_payment=False, authorizes_replay=False, verifies_delivery=False,
                    verifies_settlement=False)

    def coverage_http(self, *, paid_exchange_verified):
        """Project the original response only after the caller checks its order binding.

        Checking the transaction, settlement time and payer is also the caller's job.
        Use the coverage counter on checked settlements including missing observations.
        """
        _valid(self._closed and self._phase == "paid_response" and paid_exchange_verified is True)
        return self._fields()
