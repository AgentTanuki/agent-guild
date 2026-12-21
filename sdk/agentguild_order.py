"""A pre-payment order reference for cooperating routers. Python 3.10+, local SQLite.

Authenticate the principal, authorize every method and pin the router's identity
out of band. Call reserve before any signing. Use the same durable client key
across workers. A reservation, reference or read never authorizes a charge.
Only a trusted router may write verification results. No network or signer.
"""
from hashlib import sha256
import hmac
import json
import re
import secrets

if __package__:
    from .agentguild_handoff import HandoffJournal, Hold, _event_id
else:
    from agentguild_handoff import HandoffJournal, Hold, _event_id

PHASES = ("reserved", "claim_outcome_unknown", "authorization_recorded",
          "admitted", "work_outcome_unknown", "result_stored")
_FORMAT = "agent-guild/order-reference/1"


def _need(value):
    if not value:
        raise Hold("missing, mismatched or inconsistent order evidence")


def _bytes(value, size=1048576):
    _need(type(value) is bytes and 0 < len(value) <= size)
    return value


def _hash(value):
    return sha256(_bytes(value)).digest()


def _text(value, size):
    _need(type(value) is str and len(value) == size and re.fullmatch("[0-9a-f]+", value))
    return value


def challenge():
    """One fresh challenge per authenticated read. Consume it once at the caller."""
    return secrets.token_hex(16)


def _ref(value):
    _need(type(value) is str and value.startswith("ord_"))
    _text(value[4:], 32)
    return value


def _receipt(issuer, ref, principal_hash, key_hash, terms_hash):
    # Three fixed-size digests plus the fixed-width issuer and reference.
    data = b"ag/order/1\0" + bytes.fromhex(_text(issuer, 64)) + _ref(ref).encode("ascii")
    binding = _hash(data + principal_hash + key_hash + terms_hash).hex()
    return dict(format=_FORMAT, issuer=issuer, order_reference=ref, binding=binding)


def pin(reservation, *, issuer, principal, key, terms):
    """Rebuild the initial router binding from the local request. Authenticate first."""
    _need(type(reservation) is dict)
    expected = _receipt(issuer, reservation.get("order_reference"),
                        _hash(principal), _hash(key), _hash(terms))
    _need(reservation == expected)
    return expected


def _authorization(value):
    """Domain, token contract, signer and nonce, already checked by the caller."""
    _need(type(value) is tuple and len(value) == 4)
    chain, token, payer, nonce = value
    _need(type(chain) is int and 0 < chain < 2**256)
    for item, length in ((token, 20), (payer, 20), (nonce, 32)):
        _need(type(item) is bytes and len(item) == length)
    return chain, _hash(b"ag/authorization/1\0" + chain.to_bytes(32, "big") + token + payer + nonce)


class TermsConflict(Hold):
    """One authenticated principal and key already name other exact terms.

    Do not try new keys. Return this state only to that authenticated buyer.
    """
    code = "terms_conflict"

    def __init__(self):
        super().__init__(self.code)


def _same_terms(actual, expected):
    _need(type(actual) is bytes and len(actual) == 32)
    if not hmac.compare_digest(actual, expected):
        raise TermsConflict()


class Router:
    """Exclusive adapter on a new, pinned journal. No direct writes via HandoffJournal."""

    @staticmethod
    def create(path):
        """Provision once in a private directory. Retain the returned ID separately."""
        identity = HandoffJournal.create(path)
        with HandoffJournal(path, identity)._transaction(True) as db:
            db.execute("""CREATE TABLE reservations (
                principal BLOB NOT NULL, operation BLOB NOT NULL, binding BLOB NOT NULL,
                reference TEXT NOT NULL UNIQUE, claim BLOB UNIQUE, authorization BLOB UNIQUE,
                PRIMARY KEY(principal, operation),
                CHECK (authorization IS NULL OR claim IS NOT NULL)
            )""")
        return identity

    def __init__(self, path, identity):
        self._jobs = HandoffJournal(path, _text(identity, 64))
        self.issuer = _hash(b"ag/router/1\0" + bytes.fromhex(identity)).hex()

    def reserve(self, principal, key, terms):
        """Same authenticated client and key recover the first reservation on identical terms."""
        a, k, t = map(_hash, (principal, key, terms))
        with self._jobs._transaction(True) as db:
            found = db.execute("SELECT binding,reference FROM reservations "
                               "WHERE principal=? AND operation=?", (a, k)).fetchone()
            if found is None:
                ref = "ord_" + secrets.token_hex(16)
                db.execute("INSERT INTO reservations(principal,operation,binding,reference) "
                           "VALUES(?,?,?,?)", (a, k, t, ref))
            else:
                bound, ref = found
                _same_terms(bound, t)
            return _receipt(self.issuer, ref, a, k, t)

    def find(self, principal, key, terms):
        """Read-only recovery after a lost prepare response. A miss cannot reserve anything."""
        a, k, t = map(_hash, (principal, key, terms))
        with self._jobs._transaction(False) as db:
            row = db.execute("SELECT reference,binding FROM reservations "
                             "WHERE principal=? AND operation=?", (a, k)).fetchone()
            _need(row)
            _same_terms(row[1], t)
            return _receipt(self.issuer, row[0], a, k, t)

    def claim(self, principal, key, terms, reservation):
        """One internal owner. Losing this response blocks the order, including after restart."""
        pin(reservation, issuer=self.issuer, principal=principal, key=key, terms=terms)
        ticket = secrets.token_bytes(32)
        with self._jobs._transaction(True) as db:
            changed = db.execute("UPDATE reservations SET claim=? WHERE principal=? AND operation=? "
                                 "AND binding=? AND reference=? AND claim IS NULL",
                                 (_hash(ticket), _hash(principal), _hash(key), _hash(terms),
                                  reservation["order_reference"]))
            _need(changed.rowcount == 1)
        return ticket

    def record_authorization(self, principal, key, terms, reservation, ticket, authorization):
        """After the router verifies the signed authorization and exact offer, bind its identity."""
        pin(reservation, issuer=self.issuer, principal=principal, key=key, terms=terms)
        _need(type(ticket) is bytes and len(ticket) == 32)
        _, ident = _authorization(authorization)
        with self._jobs._transaction(True) as db:
            changed = db.execute("UPDATE reservations SET authorization=? "
                                 "WHERE principal=? AND operation=? AND binding=? AND reference=? "
                                 "AND claim=? AND (authorization IS NULL OR authorization=?)",
                                 (ident, _hash(principal), _hash(key), _hash(terms),
                                  reservation["order_reference"], _hash(ticket), ident))
            _need(changed.rowcount == 1)

    def _check(self, principal, key, terms, reservation, expected=None):
        pin(reservation, issuer=self.issuer, principal=principal, key=key, terms=terms)
        with self._jobs._transaction(False) as db:
            row = db.execute("SELECT authorization FROM reservations WHERE principal=? "
                             "AND operation=? AND binding=? AND reference=? AND claim IS NOT NULL",
                             (_hash(principal), _hash(key), _hash(terms), reservation["order_reference"])).fetchone()
            _need(row and type(row[0]) is bytes and len(row[0]) == 32)
            if expected is not None:
                _need(hmac.compare_digest(row[0], expected))

    def admit_verified(self, principal, key, terms, reservation, authorization, *, verified_event):
        """Router only. Verify event, economic terms, finality and authorization linkage FIRST."""
        chain, ident = _authorization(authorization)
        _need(_event_id(verified_event) is not None and verified_event[0] == chain)
        # The verified binding never changes. Event uniqueness and admission are
        # one transaction in the original job journal, across all principals.
        self._check(principal, key, terms, reservation, ident)
        receipt = self._jobs.admit(principal, key, terms, verified_event=verified_event)
        _need(receipt["state"] in ("queued", "started_outcome_unknown", "stored"))
        return receipt

    def start(self, principal, key, terms, reservation):
        """Exactly one local worker can claim admitted work. Losing the ticket keeps it held."""
        self._check(principal, key, terms, reservation)
        return self._jobs.start(principal, key, terms)

    def finish(self, principal, key, terms, reservation, worker_ticket, result):
        self._check(principal, key, terms, reservation)
        return self._jobs.finish(principal, key, terms, worker_ticket, result)

    def original(self, principal, key, terms, reservation):
        """Call only after independently checking the caller's current entitlement."""
        self._check(principal, key, terms, reservation)
        return self._jobs.original(principal, key, terms)

    def status(self, principal, order_reference, read_challenge):
        """Read-only. The principal must come from trusted transport authentication."""
        who = _hash(principal)
        _ref(order_reference)
        _text(read_challenge, 32)
        with self._jobs._transaction(False) as db:
            row = db.execute(
                "SELECT r.operation,r.binding,r.claim,r.authorization,j.binding,j.task,j.event,"
                "j.owner,j.digest,j.result FROM reservations r LEFT JOIN jobs j "
                "ON r.principal=j.principal AND r.operation=j.operation "
                "WHERE r.principal=? AND r.reference=?", (who, order_reference)).fetchone()
            _need(row)
            k, t, claim, authorization, job_binding, task, event, owner, digest, result = row
            _need(all(type(x) is bytes and len(x) == 32 for x in (who, k, t)))
            for value in (claim, authorization, event, owner, digest):
                _need(value is None or type(value) is bytes and len(value) == 32)
            present = tuple(x is not None for x in (claim, authorization, event, owner, digest))
            rev = sum(present)
            _need(present == (True,)*rev + (False,)*(5-rev))
            _need((digest is None and result is None) or (digest is not None and _hash(result) == digest))
            if rev >= 3:
                _need(job_binding == t)
                _text(task, 32)
            else:
                _need(job_binding is None and task is None)
            return dict(_receipt(self.issuer, order_reference, who, k, t),
                        phase=PHASES[rev], revision=rev, challenge=read_challenge,
                        result_sha256=digest.hex() if digest is not None else None)


def check_read(reservation, reply, *, read_challenge, prior=None):
    """Check a fresh authenticated response against a previously pinned reservation.

    Transport authentication, challenge freshness and durable retention of the
    last good observation are caller responsibilities. A miss or failure is a hold.
    """
    _need(type(reservation) is dict and set(reservation) == {"format", "issuer", "order_reference", "binding"})
    _need(reservation["format"] == _FORMAT)
    _text(reservation["issuer"], 64)
    _text(reservation["binding"], 64)
    _ref(reservation["order_reference"])
    _need(type(reply) is dict and set(reply) == set(reservation) | {"phase", "revision", "challenge", "result_sha256"})
    _need(all(reply[k] == v for k, v in reservation.items()))
    _need(_text(reply["challenge"], 32) == _text(read_challenge, 32))
    n = reply["revision"]
    _need(type(n) is int and 0 <= n < len(PHASES) and reply["phase"] == PHASES[n])
    if n == len(PHASES)-1:
        _text(reply["result_sha256"], 64)
    else:
        _need(reply["result_sha256"] is None)
    if prior is not None:
        _need(type(prior) is dict and prior.get("challenge") != read_challenge)
        check_read(reservation, prior, read_challenge=prior.get("challenge"))
        _need(n >= prior["revision"])
        if n == prior["revision"]:
            _need(reply["result_sha256"] == prior["result_sha256"])
    return dict(reply)


def review(*, expected_file_sha256=None, candidate=None, inclusion="unknown", entitlement="unknown"):
    """Three separate local observations. Supply verified facts, never guesses.

    File comparison uses a separately retained digest. Inclusion and entitlement
    are caller-verified inputs for the exact order. No status label grants either.
    """
    _need(inclusion in ("unknown", "confirmed", "absent_in_checked_range"))
    _need(entitlement in ("unknown", "granted", "denied"))
    if expected_file_sha256 is not None:
        _text(expected_file_sha256, 64)
    if candidate is not None:
        _bytes(candidate)
    file_state = "unknown"
    if expected_file_sha256 is not None and candidate is not None:
        file_state = "match" if _hash(candidate).hex() == expected_file_sha256 else "different"
    return dict(file_agreement=file_state, inclusion=inclusion, order_entitlement=entitlement,
                payment_hold=True, authorized_actions=[])


def recover(router, principal, key, terms, reservation, *, read_challenge, prior=None):
    """An authenticated local check. No signing, submission, result access or writes."""
    checked = pin(reservation, issuer=router.issuer, principal=principal, key=key, terms=terms)
    response = router.status(principal, checked["order_reference"], read_challenge)
    return check_read(checked, response, read_challenge=read_challenge, prior=prior)


def _pairs(items):
    obj = dict(items)
    _need(len(obj) == len(items))
    return obj


def query(order_reference, read_challenge):
    """Form a small JSON body using only the reference and a fresh read challenge."""
    return json.dumps({"order_reference": _ref(order_reference),
                       "challenge": _text(read_challenge, 32)}, separators=(",", ":")).encode("ascii")


def read_status(raw, reservation, *, read_challenge, prior=None):
    """Buyer side. Check the bounded response from the authenticated router."""
    try:
        obj = json.loads(_bytes(raw, 1024).decode("ascii"), object_pairs_hook=_pairs)
    except (ValueError, RecursionError):
        raise Hold("unreadable status") from None
    return check_read(reservation, obj, read_challenge=read_challenge, prior=prior)


def status_app(router):
    """A free WSGI read route for a cooperating seller, behind authentication.

    Trusted middleware must set the non-HTTP 'ag.verified_principal' to the
    authorized account's canonical bytes after checking read permission.
    Run outside payment middleware. This function does not open a socket.
    """
    def app(environ, start_response):
        code, payload = "400 Bad Request", b'{"status":"unknown"}'
        path_ok = (environ.get("PATH_INFO") == "/order-status" and
                   environ.get("REQUEST_METHOD") == "POST" and
                   not environ.get("QUERY_STRING"))
        principal = environ.get("ag.verified_principal")
        length = environ.get("CONTENT_LENGTH")
        if not path_ok:
            code = "404 Not Found"
        elif type(principal) is not bytes or not principal:
            code = "403 Forbidden"
        elif (environ.get("CONTENT_TYPE") == "application/json"
              and all(k not in environ for k in ("HTTP_PAYMENT_SIGNATURE", "HTTP_X_PAYMENT",
                       "HTTP_PAYMENT", "HTTP_X_PAYMENT_SIGNATURE", "HTTP_TRANSFER_ENCODING",
                       "HTTP_CONTENT_ENCODING")) and type(length) is str
              and re.fullmatch("[1-9][0-9]{0,2}", length) and int(length) <= 256):
            try:
                raw = environ["wsgi.input"].read(int(length))
                _need(type(raw) is bytes and len(raw) == int(length))
                req = json.loads(raw.decode("ascii"), object_pairs_hook=_pairs)
                _need(type(req) is dict and set(req) == {"order_reference", "challenge"})
                ref, salt = _ref(req["order_reference"]), _text(req["challenge"], 32)
            except (Hold, ValueError, OSError, KeyError, RecursionError):
                pass
            else:
                try:
                    status = router.status(principal, ref, salt)
                    payload = json.dumps(status, sort_keys=True, separators=(",", ":")).encode("ascii")
                    code = "200 OK"
                except Hold:
                    # A read failure and a missing binding are both inconclusive.
                    code = "503 Service Unavailable"
        start_response(code, [("Cache-Control", "no-store"), ("Content-Type", "application/json"),
                              ("Content-Length", str(len(payload)))])
        return [payload]

    return app
