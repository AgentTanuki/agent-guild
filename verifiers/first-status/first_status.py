"""A seller's fixed, free snapshot of one original status. Local research fixture.

There is no metered fallback, fresh polling, send capability, or wallet. Pin the
companion handoff and terms libraries from this revision. Only a trusted seller
may issue a slot. Authenticate and check continuing access on every read first.
"""
from hashlib import sha256
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sdk"))
from agentguild_handoff import HandoffJournal, Hold, _binding, _hash
from agentguild_status_terms import ASSET, binding, parse


def scope(*, seller, principal, operation, request_sha256, target, quote_digest):
    """Both parties derive this independently. Order is the original request hash.

    The caller's stable job key, not the missing task ID, is the lookup value.
    """
    try:
        return binding(seller=seller, principal=principal, order=_binding(request_sha256),
                       status_id=operation, target=target, quote_digest=quote_digest)
    except ValueError as error:
        raise Hold("invalid binding") from error


def _utc(value):
    if type(value) is not int or not 0 < value <= 253402300799:
        raise Hold("unknown time")
    return value


def _now():
    return time.time_ns() // 1_000_000_000


class FirstStatus(HandoffJournal):
    """A dedicated lookup, with one immutable view per authenticated job.

    Uses the seller's authoritative job store. Do not put it in front of
    another seller's metered route. Inherited job operations are private.
    """
    @staticmethod
    def create(path):
        identity = HandoffJournal.create(path)
        with FirstStatus(path, identity)._transaction(True) as db:
            db.execute("""CREATE TABLE free_view(
                principal BLOB NOT NULL, operation BLOB NOT NULL, scope TEXT NOT NULL UNIQUE,
                starts INTEGER NOT NULL, expires INTEGER NOT NULL, body BLOB, digest BLOB,
                PRIMARY KEY(principal, operation),
                CHECK (starts < expires),
                CHECK ((body IS NULL) = (digest IS NULL))
            )""")
        return identity

    def issue(self, *, context, starts_at, expires_at):
        """Seller-only. Once per existing, admitted job under this new contract.

        Issue before any status access. Never infer unused credit from a lost
        response or use this to reset, amend or extend a pre-existing allowance.
        """
        key = _hash(context["principal"]), _hash(context["operation"])
        expected = _binding(context["request_sha256"])
        code = scope(**context)
        if _utc(starts_at) >= _utc(expires_at):
            raise Hold("bad window")
        with self._transaction(True) as db:
            row = db.execute("SELECT 1 FROM jobs WHERE principal=? AND operation=? "
                             "AND binding=? AND task IS NOT NULL", (*key, expected)).fetchone()
            if not row:
                raise Hold("job not bound")
            db.execute("INSERT INTO free_view(principal, operation, scope, starts, expires) "
                       "VALUES (?,?,?,?,?)", (*key, code, starts_at, expires_at))
        return dict(binding_sha256=code, status_read=dict(
            v=1, method="GET", key="client_key", access="session",
            idempotent=True, terminal_immutable=True, asset=ASSET, fee_atomic="0",
            starts_at=starts_at, expires_at=expires_at, first_after_expiry_atomic="unavailable"))

    def read(self, *, context, authenticated_principal, session_until, exact_cap, cached_only):
        """Internal seller operation. The only returnable bytes are the saved observation.

        The authenticated principal and session cutoff come from the server's
        trusted session. 'cached_only' refuses to create a snapshot. A hold never
        switches to another route. The second return value is for local metrics.
        """
        if (type(exact_cap) is not str or exact_cap != "0" or type(cached_only) is not bool or
                type(authenticated_principal) is not bytes or authenticated_principal != context["principal"]):
            raise Hold("requires authorised zero-cost access")
        _utc(session_until)
        key = _hash(authenticated_principal), _hash(context["operation"])
        code = scope(**context)
        with self._transaction(True) as db:
            row = db.execute("SELECT starts, expires, body, digest FROM free_view "
                             "WHERE principal=? AND operation=? AND scope=?", (*key, code)).fetchone()
            if not row:
                raise Hold("inconclusive")
            start, end, body, checksum = row
            stop = min(_utc(end), session_until)
            instant = _utc(_now())
            if not _utc(start) <= instant < stop:
                raise Hold("not active")
            fresh = body is None
            if fresh:
                if cached_only:
                    raise Hold("no frozen view")
                observation = self._read(db, key, _binding(context["request_sha256"]))
                if observation["state"] not in ("queued", "started_outcome_unknown", "stored"):
                    raise Hold("inconclusive")
                frozen = dict(binding_sha256=code, observed_at=instant, snapshot=observation,
                              fee_atomic="0", delivery_proven=False, authorizes_replay=False,
                              authorizes_payment=False)
                body = json.dumps(frozen, sort_keys=True, separators=(",", ":")).encode("ascii")
                checksum = sha256(body).digest()
                changed = db.execute("UPDATE free_view SET body=?, digest=? "
                                     "WHERE principal=? AND operation=? AND body IS NULL",
                                     (body, checksum, *key))
                if changed.rowcount != 1:
                    raise Hold("conflict")
            if type(body) is not bytes or sha256(body).digest() != checksum:
                raise Hold("saved view inconsistent")
            view = parse(body)
            if view.get("binding_sha256") != code or not start <= _utc(view.get("observed_at")) <= instant:
                raise Hold("different job or time")
            if not instant <= _utc(_now()) < stop:
                raise Hold("window changed")
        # Once committed, a lost reply cannot cause another fresh read.
        if not instant <= _utc(_now()) < stop:
            raise Hold("outside response window")
        return body, fresh
