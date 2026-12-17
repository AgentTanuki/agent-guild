"""Private reconciliation of redacted records from cooperating workers, Python 3.10+.

No network, credentials, payment, status read or replay. The protected source is
one coordinator's journal snapshot. A digest supplied by a worker is insufficient.
"""
from collections import defaultdict
from hashlib import sha256
import json
import re
import sys
from types import SimpleNamespace

INPUT = "agent-guild/swarm-observations/v1"
OUTPUT = "agent-guild/swarm-review/v1"
MAX_BYTES = 2 * 1024 * 1024
MAX_BATCHES = 128
MAX_ROWS = 32
COLUMNS = ("purchase", "terms", "authorization", "transfer")
REQUIRED = {"purchase", "terms", "authorization", "settlement", "delivered"}
FLAGS = {"delivered", "original_retained", "seller_replay_verified"}
CHOICES = {
    "settlement": ("unknown", "pending", "consumed", "confirmed", "unused_after_expiry"),
    "response_state": ("unspecified", "no_http_status", "accepted_pending",
                       "request_error", "server_error", "empty_body"),
    "job_lookup": ("unspecified", "task_id", "client_key", "unavailable",
                   "inconclusive", "conflict"),
    "status_fee": ("unspecified", "unknown", "may_charge", "verified_free"),
    "refund_state": ("unspecified", "reported", "wallet_pending", "account_credit",
                     "unused_balance", "wallet_transfer"),
}
ALLOWED = set(COLUMNS) | FLAGS | set(CHOICES)


class Hold(ValueError):
    """A fixed reason code. Do not echo input on a failure."""


def require(condition, reason="invalid_observations"):
    if not condition:
        raise Hold(reason)


def integer(n, limit):
    return type(n) is int and 1 <= n <= limit


def unique(items):
    out = {}
    for k, v in items:
        require(k not in out, "duplicate_field")
        out[k] = v
    return out


def invalid(_):
    raise Hold("invalid_number")


def bounded_number(token):
    # Reject oversized integers even on runtimes without an interpreter limit.
    require(len(token) <= 10, "invalid_number")
    return int(token)


def read_document(raw, retained_sha256):
    require(type(raw) is bytes and 0 < len(raw) <= MAX_BYTES, "input_size")
    require(type(retained_sha256) is str and re.fullmatch("[a-f0-9]{64}", retained_sha256)
            and sha256(raw).hexdigest() == retained_sha256, "check_snapshot")
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=unique,
                          parse_int=bounded_number, parse_float=invalid, parse_constant=invalid)
    except Hold:
        raise
    except (UnicodeError, ValueError, RecursionError):
        raise Hold("invalid_json") from None


def translate(part):
    """The same temporary number in different workers' batches is unrelated."""
    require(type(part) is dict and set(part) == {"slot", "links", "attempts"})
    links, rows = part["links"], part["attempts"]
    require(type(rows) is list and 1 <= len(rows) <= MAX_ROWS, "attempt_count")
    require(type(links) is dict and set(links) == set(COLUMNS), "missing_map")
    used = {c: set() for c in COLUMNS}
    for c in COLUMNS:
        table = links[c]
        require(type(table) is dict and len(table) <= MAX_ROWS, "invalid_map")
        for key, val in table.items():
            require(re.fullmatch(r"(?:[1-9]|[12][0-9]|3[0-2])", key)
                    and integer(val, 2**31 - 1), "invalid_map")
        require(len(set(table.values())) == len(table), "ambiguous_map")

    for source in rows:
        require(type(source) is dict and REQUIRED <= set(source) <= ALLOWED)
        args = {}
        for f in FLAGS:
            value = source.get(f, False)
            require(type(value) is bool)
            args[f] = value
        for f, allowed in CHOICES.items():
            value = source.get(f, "unspecified")
            require(type(value) is str and value in allowed)
            args[f] = value
        for c in COLUMNS:
            val = source.get(c)
            if c == "transfer" and val is None:
                args[c] = None
            else:
                require(integer(val, MAX_ROWS), "invalid_alias")
                name = str(val)
                require(name in links[c], "unmapped_alias")
                used[c].add(name)
                args[c] = links[c][name]
        yield SimpleNamespace(**args)
    require(all(used[k] == set(links[k]) for k in COLUMNS), "extra_binding")


# Copied from live/guild/app/recovery.py at a6dc73bb81dc34cbbc56d55942161153afb7a2b0.
# The optional parity test compares both source and behaviour to that checkout.
REFUND_CHECK = {
    "reported": "identify_refund_method",
    "wallet_pending": "wait_for_wallet_transfer",
    "account_credit": "separate_account_credit",
    "unused_balance": "check_unused_balance_release",
    "wallet_transfer": "verify_wallet_return_locally",
}


def _decide(rows, reused):
    """Do not let a successful row hide another charge or changed terms."""
    transfers = {r.transfer for r in rows if r.transfer is not None}
    alerts = []
    if len(transfers) > 1:
        alerts.append("multiple_transfers")
    if len({r.terms for r in rows}) > 1:
        alerts.append("terms_changed")
    if len({r.authorization for r in rows}) > 1:
        alerts.append("multiple_authorizations")
    if reused:
        alerts.append("reference_reused_across_purchases")
    if (any((r.settlement == "confirmed") != (r.transfer is not None) for r in rows)
            or len({r.settlement for r in rows}) > 1):
        alerts.append("inconsistent_evidence")

    refunds = {r.refund_state for r in rows} - {"unspecified"}
    states = {r.response_state for r in rows}
    lookup = {r.job_lookup for r in rows}
    if "conflict" in lookup:
        alerts.append("job_binding_conflict")
    # Keep settlement and fulfillment separate. A pending job or a rejected
    # request calls for different handling even with verified seller replay.
    follow_up = None
    if not any(r.delivered for r in rows):
        if "request_error" in states and "accepted_pending" not in states:
            follow_up = "check_original_request"
        elif "inconclusive" in lookup:
            follow_up = "hold_for_late_result"
        elif "task_id" in lookup:
            follow_up = "check_existing_job"
        elif "client_key" in lookup:
            follow_up = "lookup_by_client_key"
        elif "unavailable" in lookup:
            follow_up = "hold_without_lookup"
        elif "accepted_pending" in states:
            follow_up = "check_existing_job"
        elif states.intersection({"no_http_status", "empty_body"}):
            follow_up = "check_delivery_status"
    # A status endpoint can itself be metered. Select the most restrictive
    # report across all attempts at this purchase, regardless of their order.
    # Omitting the field preserves v1 decisions, subject to the local checks.
    fees = {r.status_fee for r in rows}
    status_read = None
    late = follow_up == "hold_for_late_result"
    if (not alerts and not any(r.delivered for r in rows) and fees != {"unspecified"}
            and follow_up != "check_original_request"):
        if "may_charge" in fees:
            status_read = "hold_may_charge"
        elif fees != {"verified_free"}:
            status_read = "hold_unknown_price"
        elif not late:
            if not lookup.intersection({"task_id", "client_key"}) or "unavailable" in lookup:
                status_read = "hold_missing_binding"
            else:
                status_read = "verify_free_read_locally"
        if not late and status_read != "verify_free_read_locally":
            follow_up = "hold_without_lookup"
    if alerts:
        action = "hold_and_compare_receipts"
    elif refunds and transfers:
        action = "hold_and_check_refund"
    elif any(r.delivered for r in rows):
        action = "retain_result" if transfers else "check_settlement_only"
    elif rows[0].settlement == "unused_after_expiry":
        action = "verify_original_expiry_and_nonpayment"
    elif rows[0].settlement == "pending":
        action = "wait_for_confirmation"
    elif rows[0].settlement == "consumed":
        # EIP-3009 nonce consumption includes cancellation.
        action = "distinguish_transfer_from_cancellation"
    elif refunds:
        action = "check_authorization_locally"
    elif follow_up:
        action = follow_up if transfers else "check_authorization_locally"
    elif all(r.original_retained and r.seller_replay_verified for r in rows):
        action = "check_original_replay_policy"
    elif transfers:
        action = "request_missing_delivery"
    else:
        action = "check_authorization_locally"
    result = {"purchase": rows[0].purchase, "action": action, "alerts": alerts,
              "distinct_reported_transfers": len(transfers)}
    # Preserve conflicts and original charge checks. A remedy can coexist
    # with delivery. Suppress any lookup or replay while reconciling it.
    if refunds:
        result.update(refund_check=(REFUND_CHECK[next(iter(refunds))] if len(refunds) == 1
                                    else "compare_refund_records"),
                      refund_states=sorted(refunds), wallet_return_verified=False,
                      restores_budget=False)
        return result
    if follow_up and not alerts:
        result["delivery_check"] = follow_up
    # A failed lookup and a fee warning can both be true. Keep the
    # unresolved delivery decision, even if a successor has a fresh counter
    # or a verified free price. A price alone never clears a late result.
    if late and not alerts and fees != {"unspecified"}:
        result["status_handoff"] = {
            "open": "previous_lookup_unresolved",
            "next": "inspect_shared_journal_locally",
            "uncertainty": "seller_may_have_counted_lookup",
            "authorizes_status_read": False,
        }
    if status_read:
        result["status_read"] = status_read
    return result


def report(raw, retained_sha256):
    doc = read_document(raw, retained_sha256)
    require(type(doc) is dict and set(doc) == {"schema", "expected_batches", "batches"}
            and doc["schema"] == INPUT, "wrong_schema")
    batches = doc["batches"]
    count = doc["expected_batches"]
    require(integer(count, MAX_BATCHES) and type(batches) is list and len(batches) == count,
            "incomplete_batch_set")
    groups, owners = defaultdict(list), defaultdict(set)
    slots = set()
    for part in batches:
        require(type(part) is dict and integer(part.get("slot"), count)
                and part["slot"] not in slots, "incomplete_batch_set")
        slots.add(part["slot"])
        # Validate every binding and row before deriving any decisions.
        for row in translate(part):
            groups[row.purchase].append(row)
            owners["authorization", row.authorization].add(row.purchase)
            if row.transfer is not None:
                owners["transfer", row.transfer].add(row.purchase)

    reused = defaultdict(set)
    for (field, _), ids in owners.items():
        if len(ids) > 1:
            for p in ids:
                reused[p].add(field)

    decisions = []
    for p, rows in sorted(groups.items()):
        decision = _decide(rows, bool(reused[p]))
        if reused[p]:
            decision["reused_columns"] = sorted(reused[p])
        decisions.append(decision)
    return {
        "schema": OUTPUT, "status": "review_locally", "cost_credits": 0,
        "batches": count, "attempts": sum(map(len, groups.values())),
        "purchases": len(groups), "purchases_with_alerts": sum(bool(d["alerts"]) for d in decisions),
        "payment_hold": True, "authorized_actions": [],
        "authorizes_payment": False, "authorizes_replay": False, "authorizes_status_read": False,
        "decisions": decisions,
        "scope": "Local observations only. Preserve evidence. Verify journal bindings, delivery, "
                 "terms and settlement independently. No new payment, retry, lookup or refund.",
    }


def review(raw, retained_sha256):
    try:
        return report(raw, retained_sha256)
    except Hold as exc:
        return {"schema": OUTPUT, "status": "hold", "reason": str(exc), "cost_credits": 0,
                "payment_hold": True, "authorized_actions": [], "authorizes_payment": False,
                "authorizes_replay": False, "authorizes_status_read": False, "decisions": []}


def main(args):
    if len(args) == 2 and args[0] == "--sha256":
        result = review(sys.stdin.buffer.read(MAX_BYTES + 1), args[1])
    else:
        result = review(b"", None)
        result["reason"] = "expected_--sha256_and_stdin"
    print(json.dumps(result, sort_keys=True, separators=(",", ":")))
    return 0 if result["status"] == "review_locally" else 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
