"""Buyer-side intent journal for an already authenticated cooperating router.

Local prototype. Only the job creator may enroll a job. Enforce that boundary
outside this module. Workers share one pinned private database, never replicas.
No network, signing, settlement, funding, polling or automatic replay.
"""
import json
import secrets
from hashlib import sha256

if __package__:
    from . import agentguild_order as orders
else:
    import agentguild_order as orders

Hold = orders.Hold
TermsConflict = orders.TermsConflict


def _required(value):
    if not value:
        raise Hold("intent unavailable or inconsistent")


def _digest(value):
    _required(type(value) is bytes and 0 < len(value) <= 1048576)
    return sha256(value).digest()


def _identity(issuer):
    _required(type(issuer) is str and len(issuer) == 64
              and all(c in "0123456789abcdef" for c in issuer))
    return issuer


def _decode(value):
    try:
        _required(type(value) is str and 0 < len(value) <= 2048)
        result = json.loads(value)
    except (TypeError, ValueError, RecursionError) as exc:
        raise Hold("unreadable prior observation") from exc
    _required(type(result) is dict and _encode(result) == value)
    return result


def _encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _commitment(principal_digest, issuer, key):
    # Scoped to this buyer on this router. No public low-entropy job label.
    _required(type(key) is bytes and len(key) == 32)
    return _digest(b"ag/intent/1\0" + bytes.fromhex(_identity(issuer))
                   + principal_digest + key).hex()


class IntentJournal:
    """Map a pre-existing purchase intent to a private, random 32-byte key.

    The issuer, buyer and exact terms are immutable for this intent. The key
    is unique even for a repeat purchase of the same thing. All methods
    require trusted, bounded caller inputs. A read result is never authority.
    """

    @staticmethod
    def create(path):
        identity = orders.HandoffJournal.create(path)
        with orders.HandoffJournal(path, identity)._transaction(True) as db:
            db.execute("""CREATE TABLE intents(
                buyer BLOB NOT NULL, job BLOB NOT NULL, issuer TEXT NOT NULL,
                intent_key BLOB NOT NULL UNIQUE CHECK(length(intent_key)=32),
                terms BLOB NOT NULL CHECK(length(terms)=32),
                sent INTEGER NOT NULL DEFAULT 0 CHECK(sent IN (0,1)),
                bound TEXT, prior TEXT, PRIMARY KEY(buyer, job),
                CHECK(bound IS NULL OR sent=1), CHECK(prior IS NULL OR bound IS NOT NULL)
            )""")
        return identity

    def __init__(self, path, identity):
        self._book = orders.HandoffJournal(path, _identity(identity))

    @staticmethod
    def _match(db, who, job, issuer, terms):
        row = db.execute("SELECT issuer,terms,intent_key,sent,prior,bound FROM intents "
                         "WHERE buyer=? AND job=?", (who, job)).fetchone()
        _required(row and row[0] == _identity(issuer))
        orders._same_terms(row[1], terms)
        _required(type(row[2]) is bytes and len(row[2]) == 32 and row[3] in (0, 1))
        return row[2:]

    def enroll(self, principal, intent, issuer, terms):
        """Creator only. Commit before dispatch. Return a commitment, never a bearer key."""
        who, job, t = map(_digest, (principal, intent, terms))
        _identity(issuer)
        with self._book._transaction(True) as db:
            exists = db.execute("SELECT 1 FROM intents WHERE buyer=? AND job=?", (who, job)).fetchone()
            if not exists:
                db.execute("INSERT INTO intents(buyer,job,issuer,intent_key,terms) VALUES (?,?,?,?,?)",
                           (who, job, issuer, secrets.token_bytes(32), t))
            key, _, _, _ = self._match(db, who, job, issuer, t)
            return _commitment(who, issuer, key)

    def claim_reservation(self, principal, intent, issuer, terms):
        """One worker obtains the private key for a single reservation attempt.

        Never log or publish this return value. The durable mark means the
        attempt may have happened, even if the process dies before calling.
        """
        who, job, t = map(_digest, (principal, intent, terms))
        with self._book._transaction(True) as db:
            key, _, _, _ = self._match(db, who, job, issuer, t)
            changed = db.execute("UPDATE intents SET sent=1 WHERE buyer=? AND job=? AND sent=0",
                                 (who, job))
            _required(changed.rowcount == 1)
            return key

    def record_reference(self, principal, intent, issuer, terms, reservation):
        """Store an authenticated reservation or lookup result before reading status."""
        who, job, t = map(_digest, (principal, intent, terms))
        with self._book._transaction(True) as db:
            key, sent, _, bound = self._match(db, who, job, issuer, t)
            _required(sent == 1)
            receipt = orders.pin(reservation, issuer=issuer, principal=principal,
                                 key=key, terms=terms)
            # Store the locator too. A later status read needs no second
            # lookup by key. Never replace it with a different reference.
            _required(bound is None or bound == _encode(receipt))
            if bound is None:
                db.execute("UPDATE intents SET bound=? WHERE buyer=? AND job=?",
                           (_encode(receipt), who, job))
            return receipt

    def recover(self, router, principal, intent, terms, *, authenticated_free_lookup=False):
        """Look up the existing key, verify the status, and persist its binding.

        Supply only the trusted local router after authenticating the seller,
        confirming both reads are free and disabling redirects and payments.
        A lookup miss or exception means hold. Never substitute a new key.
        """
        _required(authenticated_free_lookup is True)
        who, job, t = map(_digest, (principal, intent, terms))
        issuer = _identity(router.issuer)
        with self._book._transaction(False) as db:
            key, sent, _, recorded = self._match(db, who, job, issuer, t)
            _required(sent == 1)

        # No SQLite writer transaction across a call to the other party.
        if recorded is None:
            receipt = self.record_reference(principal, intent, issuer, terms,
                                            router.find(principal, key, terms))
        else:
            receipt = orders.pin(_decode(recorded), issuer=issuer, principal=principal,
                                 key=key, terms=terms)
        challenge = orders.challenge()
        reply = router.status(principal, receipt["order_reference"], challenge)
        with self._book._transaction(True) as db:
            current, sent, previous, bound = self._match(db, who, job, issuer, t)
            _required(sent == 1 and current == key and bound == _encode(receipt))
            prior = None if previous is None else _decode(previous)
            accepted = orders.check_read(receipt, reply, read_challenge=challenge, prior=prior)
            db.execute("UPDATE intents SET prior=? WHERE buyer=? AND job=?",
                       (_encode(accepted), who, job))
        return dict(key_commitment=_commitment(who, issuer, key), binding=receipt["binding"],
                    order_reference=receipt["order_reference"], phase=accepted["phase"],
                    revision=accepted["revision"], payment_hold=True,
                    settlement="unknown", entitlement="unknown", authorized_actions=[])
