"""Find expired jobs with submissions and zero recorded awards in a saved 1F916 rail.
An empty award ledger says nothing about a private decision or a separate payment.
"""
import json
from pathlib import Path
import re
import sys

from check_book import Incomplete, check
from agentguild_commissions import _pairs, encode, number

COUNTS = ("submissions", "awards", "worker_bindings", "verifier_bindings",
          "worker_receipts", "verifier_receipts")
ZERO = ("amount_paid_atomic", "currently_due_atomic", "overdue_unpaid_atomic",
        "outstanding_awarded_atomic", "maximum_remaining_liability_atomic")


def _count(v):
    check(type(v) is int and 0 <= v < 2**53, "count")
    return v


def _read(raw):
    check(type(raw) is bytes and len(raw) <= 8_000_000, "size")
    d = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs)
    encode(d)  # Reject non-finite values, including in the unused aggregates.
    now = number(d["now"])
    items = d["listings"]
    t = d["totals"]
    check(type(items) is list and len(items) == number(t["listings"]), "incomplete ledger")
    check(len({number(x["listing_id"]) for x in items}) == len(items), "duplicate listing")
    for item in items:
        for k in COUNTS:
            _count(item[k])
        check(type(item["open"]) is bool and type(item["state"]) is str
              and number(item["settlement_version"]) in (1, 2), "unsupported version or flags")
    totals = dict(open=sum(x["open"] for x in items), awards=sum(x["awards"] for x in items),
                  submissions=sum(x["submissions"] for x in items),
                  bindings=sum(x["worker_bindings"] + x["verifier_bindings"] for x in items),
                  receipts=sum(x["worker_receipts"] + x["verifier_receipts"] for x in items),
                  v2_listings=sum(x["settlement_version"] == 2 for x in items))
    check(all(totals[k] == _count(t[k]) for k in totals), "ledger count mismatch")
    return now, items


def _closeout(x, now):
    i = x["listing_id"]
    end = number(x["expiry"])
    e = x["economics"]
    check(x["row"] == f"listing-{i}" and x["open"] is False and x["thread_mod_state"] is None
          and number(x["created_at"]) < end * 1000 < now and x["award_states"] == {}
          and x["liability_scope"] == "v2_ledger" and number(e["settlement_version"]) == 2
          and number(e["max_awards"]) > 0 and _count(e["awarded_slots_used"]) == 0
          and _count(e["available_award_capacity"]) == 0 and all(e[k] == "0" for k in ZERO),
          "outcome or cutoff conflict")
    counts = [x["worker_receipts"], x["verifier_receipts"]]
    check(all(x[k+"_receipts"] <= x[k+"_bindings"] for k in ("worker", "verifier")),
          "more receipts than routes")
    receipts = sum(counts)
    recon = x["award_receipt_reconciliation"]
    check(_count(recon["receipts_outside_award_ledger"]) == receipts and
          recon["state"] == ("receipts-outside-award-ledger" if receipts else "aligned"), "unjoined receipts")
    token = x["asset"]["token"]
    check(number(x["asset"]["chain_id"]) == 8453 and type(token) is str and
          re.fullmatch(r"0x[0-9a-f]{40}", token) and int(token, 16), "asset")
    amounts = x["receipted_paid_atomic_by_asset"]
    unit = "8453:" + token
    check(type(amounts) is dict and (set(amounts) == {unit} if receipts else not amounts), "receipt totals")
    if receipts:
        check(type(amounts[unit]) is str and re.fullmatch("[1-9][0-9]{0,77}", amounts[unit]), "amount")
    observed = x["observed_payments"]
    if observed is not None:
        _count(observed)
    return dict(listing=i, expired_s=end, submissions=x["submissions"], recorded_awards=0,
                new_award_capacity=0, decision_reason="not_in_this_view",
                worker_receipts=counts[0], verifier_receipts=counts[1],
                receipts_atomic=amounts, observed_transfers=observed,
                payment_evidence_listed=bool(receipts or observed), replay_authorized=False)


def screen(raw):
    """Historical screen for the requester-settled v2 cohort. Never infers debt."""
    try:
        now, items = _read(raw)
        chosen = [_closeout(x, now) for x in items if
                  x["settlement_version"] == 2 and x["settlement_mode"] == "requester" and
                  x["state"] == "expired" and x["submissions"] and x["awards"] == 0]
        return dict(as_of_ms=now, ledger_listings=len(items), expired_without_award=len(chosen),
                    submissions=sum(x["submissions"] for x in chosen),
                    with_worker_receipts=sum(bool(x["worker_receipts"]) for x in chosen),
                    with_verifier_receipts=sum(bool(x["verifier_receipts"]) for x in chosen),
                    no_observation_count=sum(x["observed_transfers"] is None for x in chosen),
                    rows=chosen, replay_authorized=False)
    except (KeyError, TypeError, ValueError, RecursionError, OverflowError) as exc:
        raise Incomplete("unusable or unsupported public rail") from exc


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: python closeout.py RAIL.json")
    try:
        with Path(sys.argv[1]).open("rb") as stream:
            print(encode(screen(stream.read(8_000_001))).decode())
    except (OSError, Incomplete):
        print('{"result":"incomplete","replay_authorized":false}')
        raise SystemExit(2)
