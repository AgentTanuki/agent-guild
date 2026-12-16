"""Use a prior review only as a precondition for a local seller experiment.

The *entire* simulated action is copying one fictional status into a table,
in the same SQLite transaction as the seller checks. No external use, key,
grant, callback, monetary operation or instruction to another system.
"""
from hashlib import sha256

import agentguild_billing_review as gate
from agentguild_batch_terms import _digest, _json, _need, _utc

_LIMITS = dict(gate._LIMITS, remote_authority=False)
_SCHEMA = "agent-guild/fictional-seller-copy/v1"


def policy_pin(policy):
    """For the seller that independently sets up this fictional exercise."""
    _need(type(policy) is dict and set(policy) == {
        "schema", "identity", "seller", "order", "worker", "request", "until", "fixture"
    }, "policy_shape")
    _need(policy["schema"] == _SCHEMA and policy["fixture"] in ("waiting", "finished")
          and _utc(policy["until"]) and all(_digest(policy[k]) for k in
              ("identity", "seller", "order", "worker", "request")), "policy_terms")
    return sha256(b"fictional-seller-copy\n" + _json(policy)).hexdigest()


def _history(row):
    _need(row["verdict"] == "consistent_at_check" and _utc(row["decided"]) and
          _utc(row["issued"]) and _utc(row["changed"]) and
          row["issued"] <= row["decided"] <= row["changed"] and
          all(_digest(row[k]) for k in ("plan", "reviewed", "roster", "answer", "challenge")),
          "no_prior_review")
    return sha256(_json({k: row[k] for k in
        ("identity", "plan", "challenge", "issued", "verdict", "answer",
         "reviewed", "roster", "decided")})).hexdigest()


def _reply(outcome):
    return dict(outcome=outcome, authorized_actions=[], **_LIMITS)


def _head(db, row, pin):
    data = db.execute("SELECT * FROM seller_use").fetchall()
    _need(len(data) == 1 and data[0]["slot"] == 1 and data[0]["pin"] == pin,
          "unknown_seller_policy")
    h = data[0]
    _need(h["history"] == _history(row), "history_changed")
    _need(_utc(h["installed"]) and h["installed"] >= row["decided"] and
          _utc(h["until"]) and _digest(h["worker"]) and _digest(h["request"]) and
          h["fixture"] in ("waiting", "finished"), "corrupt_policy")
    # Rebuild the stored terms, including the effect itself. The caller pins
    # the seller's original policy separately, never an arbitrary cached copy.
    saved = {k: h[k] for k in ("seller", "order", "worker", "request", "until", "fixture")}
    _need(policy_pin(dict(saved, schema=_SCHEMA, identity=row["identity"])) == pin, "policy_changed")
    seq = h["copied_seq"]
    stop = h["withdrawn_seq"]
    _need((seq, stop) in ((None, None), (1, None), (None, 1), (1, 2)), "impossible_sequence")
    _need((seq is None and h["copied"] is None and h["used_at"] is None) or
          (seq == 1 and h["copied"] == h["fixture"] and _utc(h["used_at"])
           and h["installed"] <= h["used_at"] < h["until"]), "impossible_copy")
    return h


def _consistent(frozen, raw, row, queue, at):
    _need(_utc(at) and at >= row["changed"], "clock_rollback")
    if (queue["revision"] != row["reviewed"] or queue["roster"] != row["roster"] or
            gate.workers_digest(frozen["workers"]) != queue["roster"]):
        return False
    report = gate.compare_handoff(now=at, current=queue["work"], checkpoint=raw,
                                  requested_at=row["issued"], challenge=row["challenge"], **frozen)
    return (report["verified_handoff"] is True and report["action"] == "verify_binding_locally"
            and report["reason"] == "check_and_consume_locally")


def _record(db, at):
    changed = db.execute("""UPDATE seller_use
        SET copied=fixture, copied_seq=1, used_at=?
        WHERE slot=1 AND withdrawn_seq IS NULL AND copied_seq IS NULL""", (at,))
    _need(changed.rowcount == 1, "changed_during_copy")


class SellerUse:
    """The seller owns this authority. No worker is allowed direct SQL access."""

    def __init__(self, path, identity, pin):
        _need(_digest(pin), "missing_policy_pin")
        self._journal = gate.BillingReview(path, identity)
        self._pin = pin

    def install(self, policy):
        """Seller-only, once, on the authority where review history is stored.

        Nothing in a worker request can install or restore a policy. Provision
        this above the worker boundary with independently verified local terms.
        """
        _need(type(policy) is dict, "policy_shape")
        p = policy.copy()
        _need(policy_pin(p) == self._pin and p["identity"] == self._journal.identity, "wrong_policy")
        with self._journal._transaction(True) as (db, row):
            history = _history(row)
            current = gate._current(row)
            now = gate._now()
            _need(current["revision"] == row["reviewed"] and current["roster"] == row["roster"] and
                  p["worker"] in current["workers"] and row["changed"] <= now < p["until"],
                  "not_installable")
            db.execute("""CREATE TABLE seller_use (
                slot INTEGER PRIMARY KEY CHECK(slot=1), pin TEXT NOT NULL, history TEXT NOT NULL,
                seller TEXT NOT NULL, "order" TEXT NOT NULL, worker TEXT NOT NULL,
                request TEXT NOT NULL, until INTEGER NOT NULL, fixture TEXT NOT NULL, installed INTEGER NOT NULL,
                withdrawn_seq INTEGER, copied_seq INTEGER, used_at INTEGER, copied TEXT)""")
            db.execute("""INSERT INTO seller_use
                (slot, pin, history, seller, "order", worker, request, until, fixture, installed)
                VALUES(1,?,?,?,?,?,?,?,?,?)""",
                (self._pin, history, p["seller"], p["order"], p["worker"], p["request"],
                 p["until"], p["fixture"], now))
            _head(db, row, self._pin)

    def withdraw(self):
        """Supersede the effective verdict once. No reactivation of this policy."""
        with self._journal._transaction(True) as (db, row):
            h = _head(db, row, self._pin)
            if h["withdrawn_seq"] is not None:
                return _reply("already_withdrawn")
            result = db.execute("""UPDATE seller_use SET withdrawn_seq=COALESCE(copied_seq,0)+1
                                   WHERE slot=1 AND withdrawn_seq IS NULL""")
            _need(result.rowcount == 1, "not_withdrawn")
            _head(db, row, self._pin)
        return _reply("withdrawn")

    def use(self, *, config, checkpoint, challenge, worker, request):
        """Copy the nominated fictional value once, or stop. No new challenge.

        Treat any exception or lost answer as unresolved. Do not perform a
        side effect based on this method's return value.
        """
        frozen, pin = gate._freeze(config)
        _need(type(checkpoint) is bytes and 0 < len(checkpoint) <= 32768 and
              all(_digest(k) for k in (worker, request, challenge)), "wrong_request")
        with self._journal._transaction(True) as (db, row):
            h = _head(db, row, self._pin)
            _need(pin == row["plan"] and row["answer"] == sha256(checkpoint).hexdigest()
                  and challenge == row["challenge"] and request == h["request"]
                  and worker == h["worker"] and worker in frozen["workers"]
                  and frozen["order"] == h["order"] and frozen["seller"] == h["seller"],
                  "wrong_request")
            if h["copied_seq"] is not None:
                return _reply("history_only")
            if h["withdrawn_seq"] is not None:
                return _reply("superseded")
            live = gate._current(row)
            start = gate._now()
            _need(_utc(start) and start >= h["installed"], "clock_rollback")
            if start + frozen["clock_error"] >= h["until"]:
                return _reply("expired")
            if not _consistent(frozen, checkpoint, row, live, start):
                return _reply("stale_review")
            _need(gate._now() == start, "time_moved")
            # This SQL change is the entire use. No "validated" token,
            # external callback or deferred data release can escape the lock.
            _record(db, start)
            saved = _head(db, row, self._pin)
            _need(saved["copied_seq"] == 1 and saved["withdrawn_seq"] is None, "not_copied")
            _need(gate._now() == start, "time_moved")
        return _reply("copied_locally")

    def inspect(self, *, recover=False):
        """Read durable history only. This is never a current permission."""
        _need(type(recover) is bool, "recovery_flag")
        with self._journal._transaction(recover) as (db, row):
            h = _head(db, row, self._pin)
            return dict(copy_position=h["copied_seq"], withdrawal_position=h["withdrawn_seq"],
                        copied_at=h["used_at"], stored=h["copied"] is not None, authorized_actions=[],
                        **_LIMITS)
