"""Reconcile redacted purchase observations, without receiving live payments."""
from collections import Counter, defaultdict
from typing import Annotated, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, StrictBool

from . import pricing, x402


Ref = Annotated[int, Field(strict=True, ge=1, le=32)]
Outcome = Literal["recovered_original", "still_missing", "already_delivered",
                  "duplicate_charge", "blocked_valid_recovery", "incorrect_advice",
                  "unresolved"]
Need = Literal["none", "seller_replay", "settlement_proof", "refund_evidence",
               "shared_journal", "signed_batch", "other_rail"]
PriceSignal = Literal["unspecified", "free_only", "would_request_1_usdc_quote"]
EVENT = "x402_recovery_feedback"
CONTRACT = "agent-guild/x402-recovery/v1"


class Attempt(BaseModel):
    """One observation. Locally map distinct values to small integers per batch."""
    model_config = ConfigDict(extra="forbid", strict=True)
    purchase: Ref = Field(description="Same number across retries of a logical order")
    terms: Ref = Field(description="Exact method, URL, body, payer, payee, asset, network and amount")
    authorization: Ref = Field(description="Same number for the same original authorization")
    settlement: Literal["unknown", "pending", "consumed", "confirmed", "unused_after_expiry"]
    delivered: StrictBool = Field(description="True only after verifying the requested result")
    transfer: Ref | None = Field(default=None, description="Unique confirmed transfer, not a tx hash")
    original_retained: StrictBool = False
    seller_replay_verified: StrictBool = False


Batch = Annotated[list[Attempt], Field(min_length=1, max_length=32)]


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    attempts: Batch
    recipient_requires_provenance: StrictBool = False


class Report(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    outcome: Outcome
    need: Need
    signed_batch: PriceSignal = "unspecified"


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

    if alerts:
        action = "hold_and_compare_receipts"
    elif any(r.delivered for r in rows):
        action = "retain_result" if transfers else "check_settlement_only"
    elif rows[0].settlement == "unused_after_expiry":
        action = "verify_original_expiry_and_nonpayment"
    elif rows[0].settlement == "pending":
        action = "wait_for_confirmation"
    elif rows[0].settlement == "consumed":
        # EIP-3009 nonce consumption includes cancellation.
        action = "distinguish_transfer_from_cancellation"
    elif all(r.original_retained and r.seller_replay_verified for r in rows):
        action = "check_original_replay_policy"
    elif transfers:
        action = "request_missing_delivery"
    else:
        action = "check_authorization_locally"
    return {"purchase": rows[0].purchase, "action": action, "alerts": alerts,
            "distinct_reported_transfers": len(transfers)}


def reconcile(attempts: Batch, *, recipient_requires_provenance=False) -> dict:
    groups, owners = defaultdict(list), defaultdict(set)
    for row in attempts:
        groups[row.purchase].append(row)
        owners[("authorization", row.authorization)].add(row.purchase)
        if row.transfer is not None:
            owners[("transfer", row.transfer)].add(row.purchase)
    reused = {p for ids in owners.values() if len(ids) > 1 for p in ids}
    decisions = [_decide(rows, p in reused) for p, rows in groups.items()]
    host = x402.public_host()
    response = {
        "contract": CONTRACT, "cost_credits": 0, "decisions": decisions,
        "authorizes_payment": False, "authorizes_replay": False,
        "limits": "Caller observations only. No chain or delivery verification. Hold new "
                  "signatures. A replay can settle the first charge. Only consider identical "
                  "bytes at the original seller with verified idempotency, unmodified "
                  "terms, current spending authority and automatic payment disabled.",
        "local": {"journal": host + "/sdk/agentguild_purchase.py",
                  "base_usdc_nonce_check": host + "/sdk/agentguild_recovery.py",
                  "guide": "https://github.com/AgentTanuki/agent-guild/blob/main/docs/PURCHASE_RECOVERY.md"},
        "optional_feedback": {"tool": "guild_x402_recovery_feedback",
                              "http": "POST /payment-recovery/feedback",
                              "purpose": "Report an outcome or missing capability. No purchase."},
    }
    if recipient_requires_provenance and any(
            d["action"] in ("hold_and_compare_receipts", "request_missing_delivery")
            for d in decisions):
        response["optional_handoff"] = {
            "operation": "machine_envelope", "kind": "message",
            "cost_credits": pricing.price("machine_envelope"),
            "terms": host + "/envelopes", "client": host + "/sdk/agentguild_envelope_client.mjs",
            "client_dependency": host + "/sdk/agentguild_verify.mjs",
            "issue": "POST /envelopes/issue", "verify": "POST /envelopes/verify",
            "scope": "Only for a recipient requiring an authenticated exception message. "
                     "Hash the message locally. Requires separate caller proof, spending "
                     "authority and live quote. Proves sender and message integrity only. "
                     "No settlement evidence, refund or delivery guarantee.",
        }
    return response


def feedback(store, outcome: Outcome, need: Need, signed_batch: PriceSignal, *,
             surface="mcp", first_party=False):
    if (outcome not in get_args(Outcome) or need not in get_args(Need)
            or signed_batch not in get_args(PriceSignal)):
        raise ValueError("unsupported feedback")
    store.record_event(None, EVENT, surface=surface, fp=first_party, outcome=outcome, need=need,
                       signed_batch=signed_batch)
    return {"contract": CONTRACT, "recorded": True, "cost_credits": 0,
            "order_created": False, "summary": x402.public_host() + "/payment-recovery/feedback"}


def summary(store):
    events, history = store.measurement_event_view(types=(EVENT,))
    counts = Counter((e["outcome"], e["need"], e["signed_batch"]) for e in events
                     if e.get("type") == EVENT and not e.get("fp")
                     and e.get("outcome") in get_args(Outcome)
                     and e.get("need") in get_args(Need)
                     and e.get("signed_batch") in get_args(PriceSignal))
    return {"contract": CONTRACT, "unclassified_reports": [
                {"outcome": outcome, "need": need, "signed_batch": signal, "reports": count}
                for (outcome, need, signal), count in sorted(counts.items())],
            "measurement_coverage": history,
            "limits": "Voluntary reports only. Excludes known first-party calls. May contain "
                      "tests and repeats. No proof of independent operators, actual savings, "
                      "settlement, orders or willingness to pay."}
