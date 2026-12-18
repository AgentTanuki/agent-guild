"""Reconcile redacted purchase observations, without receiving live payments."""
from collections import Counter, defaultdict
from typing import Annotated, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, StrictBool

from . import pricing, x402


Ref = Annotated[int, Field(strict=True, ge=1, le=32)]
Outcome = Literal["recovered_original", "still_missing", "already_delivered",
                  "duplicate_charge", "blocked_valid_recovery", "incorrect_advice",
                  "located_transfer", "located_cancellation", "job_completed", "unresolved",
                  "found_job_by_client_key", "rejected_mismatched_job"]
Need = Literal["none", "seller_replay", "settlement_proof", "refund_evidence",
               "shared_journal", "signed_batch", "other_rail", "job_status", "complex_receipt",
               "lookup_by_client_key", "stored_result", "request_binding"]
PriceSignal = Literal["unspecified", "free_only", "would_request_1_usdc_quote"]
EVENT = "x402_recovery_feedback"
CONTRACT = "agent-guild/x402-recovery/v1"
RefundState = Literal["unspecified", "reported", "wallet_pending", "account_credit",
                      "unused_balance", "wallet_transfer"]
REFUND_CHECK = {
    "reported": "identify_refund_method",
    "wallet_pending": "wait_for_wallet_transfer",
    "account_credit": "separate_account_credit",
    "unused_balance": "check_unused_balance_release",
    "wallet_transfer": "verify_wallet_return_locally",
}


class Attempt(BaseModel):
    """One observation. Locally map distinct values to small integers per batch."""
    model_config = ConfigDict(extra="forbid", strict=True)
    purchase: Ref = Field(description="Same number across retries of a logical order")
    terms: Ref = Field(description="Exact method, URL, body, payer, payee, asset, network and amount")
    authorization: Ref = Field(description="Same number for the same original authorization")
    settlement: Literal["unknown", "pending", "consumed", "confirmed", "unused_after_expiry"]
    delivered: StrictBool = Field(description="True only after verifying the requested result")
    response_state: Literal["unspecified", "no_http_status", "accepted_pending",
                            "request_error", "server_error", "empty_body"] = Field(
        default="unspecified",
        description="Observed HTTP result if known. Use accepted_pending for 202, "
                    "request_error for 4xx, server_error for 5xx. A missing status is inconclusive.")
    job_lookup: Literal["unspecified", "task_id", "client_key", "unavailable",
                        "inconclusive", "conflict"] = Field(
        default="unspecified",
        description="Verified seller status path or last observation. client_key means the "
                    "original seller supports lookup by a retained caller key. Use inconclusive "
                    "for a miss or failed read. Never send actual IDs, keys or URLs.")
    status_fee: Literal["unspecified", "unknown", "may_charge", "verified_free"] = Field(
        default="unspecified",
        description="Fee for a separate status read with your current access. Use unknown "
                    "unless independently checked. A GET or status link alone says nothing "
                    "about price. Omit for legacy advice. Never send a URL or credential.")
    refund_state: RefundState = Field(
        default="unspecified",
        description="If a seller reports a remedy, use reported until its form is known. "
                    "A pending transfer, seller credit, unused balance release and a wallet "
                    "event require different evidence. Category only. No receipt or amount.")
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
                  "status_journal": host + "/sdk/agentguild_status.py",
                  "base_usdc_nonce_check": host + "/sdk/agentguild_recovery.py",
                  "guide": "https://github.com/AgentTanuki/agent-guild/blob/main/docs/PURCHASE_RECOVERY.md"},
        "optional_feedback": {
            "tool": "guild_x402_recovery_feedback", "http": "POST /payment-recovery/feedback",
            "purpose": "Report an outcome or missing capability. No purchase.",
            "policy": "Optional write. Public aggregates. One real outcome only if permitted. "
                      "Skip examples and rehearsals. No identifiers or payment headers.",
            "required_if_reporting": {"outcome": list(get_args(Outcome)), "need": list(get_args(Need))},
            "signed_batch": {
                "optional": True, "choices": list(get_args(PriceSignal)), "default": "unspecified",
                "question": "Would the buyer request a future independently checked, signed "
                            "batch of up to 32 Base USDC transfers at 1 USDC total?",
                "limits": "Omit if unknown. No product offered, quote, order, charge or follow-up.",
            },
        },
    }
    guidance = {
        "check_existing_job": "Check the original seller's authenticated read-only status by task ID. "
                              "If the ID was lost, only use a documented lookup by the original "
                              "client key. Otherwise hold. Never resubmit the job.",
        "lookup_by_client_key": "Use the original seller's authenticated status lookup with your "
                                "original caller identity, operation key and request fingerprint. "
                                "Verify the binding and result locally. Never send a new order.",
        "hold_without_lookup": "No verified free read path. Preserve the original order and evidence. "
                               "A local fingerprint alone cannot prove what the seller did.",
        "hold_for_late_result": "A missing record, timeout or stale status cannot rule out a late "
                                "commit. Hold and consult the seller's authoritative record. "
                                "Never turn a miss into permission to pay or retry.",
        "check_original_request": "Compare the original request to the seller contract locally. "
                                  "A rejection does not establish seller fault. Do not change and resend.",
        "check_delivery_status": "A missing or empty reply is inconclusive. Check saved results or an "
                                 "authenticated seller status route without paying. Otherwise hold.",
    }
    if any("refund_check" in d for d in decisions):
        response["local"]["refunds"] = host + "/sdk/agentguild_refunds.py"
        response["refund_policy"] = (
            "Keep the original charge, result and seller notice. A refund label, pending payout, "
            "account credit or release of unused balance cannot prove a wallet return. "
            "Compare the original payment with a separate finalized transfer to the payer "
            "and an authenticated order link locally. Count each return event once across "
            "all workers. Hold new payments, replays and status calls for the affected order. "
            "No wallet credit, budget change or order closure is authorized.")
    checks = {d.get("delivery_check") for d in decisions}
    if any(checks):
        response["delivery_guidance"] = {k: v for k, v in guidance.items() if k in checks}
        response["status_policy"] = (
            "A read can cost money. Verify the exact seller, task, caller and zero fee with "
            "current access. Otherwise hold. Disable automatic payment and redirects. "
            "Coordinate workers, respect Retry-After and stop on a 402 or ambiguous result. "
            "A 200 alone proves neither payment nor delivery.")
    if any("status_handoff" in d for d in decisions):
        response["delivery_guidance"]["hold_for_late_result"] = (
            "Read the shared order journal locally. Preserve the original receipt, request "
            "and any reply. A send record cannot prove the seller saw a request. A timeout "
            "cannot prove it did not. If the first check is free per order, a new worker's "
            "empty counter cannot restore it. Hold status calls, payments and retries. "
            "Use existing authenticated evidence to reconcile the order and any allowance.")
    if any(checks) or any("job_binding_conflict" in d["alerts"] for d in decisions):
        response["local"]["receiver_handoff"] = x402.handoff_guide()
    if any(kind == "transfer" and len(ids) > 1 for (kind, _), ids in owners.items()):
        response["local"]["event_reuse"] = x402.event_reuse_guide()
        response.setdefault("delivery_guidance", {})["shared_transfer"] = (
            "One transfer alias appears under different purchases. Hold both. Check the actual "
            "chain, transaction and log index locally. For single-use events, a cooperating "
            "receiver can compare its retained allocation. A shared alias cannot prove reuse.")
    if any("job_binding_conflict" in d["alerts"] for d in decisions):
        response.setdefault("delivery_guidance", {})["job_binding_conflict"] = (
            "Hold. Compare the caller, operation key, original request, presented request "
            "and task locally against a separately saved admission receipt. No earlier "
            "binding means the history is unverified. Do not change the operation key.")
    if any(d["action"] in ("check_authorization_locally", "distinguish_transfer_from_cancellation",
                           "hold_and_compare_receipts") for d in decisions):
        response["local"]["base_usdc_transfer_lookup"] = x402.local_transfer_guide()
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


def handoff_example(trace: dict) -> dict:
    """Published synthetic transcript and free controls. No customer lookup here."""
    queued = dict(purchase=1, terms=1, authorization=1, settlement="confirmed",
                  transfer=1, delivered=False, response_state="accepted_pending")
    variants = [
        ("client_key", "lookup_by_client_key"),
        ("unavailable", "hold_without_lookup"),
        ("inconclusive", "hold_for_late_result"),
        ("conflict", "hold_and_compare_receipts"),
    ]
    return {
        "contract": "agent-guild/handoff-example/v1", "cost_credits": 0,
        "authorizes_payment": False, "authorizes_replay": False, "synthetic": True,
        "scenario": "A paid worker lost the task ID before saving the seller's reply.",
        "receiver": x402.handoff_guide(), "trace": trace,
        "buyer_controls": {
            "http": "POST /payment-recovery/reconcile", "tool": "guild_x402_reconcile",
            "examples": [{"input": {"attempts": [dict(queued, job_lookup=state)]},
                          "expected_action": action} for state, action in variants],
        },
        "limits": "Synthetic local rehearsal. No external effects, payout or claim of independent "
                  "use. No secrets, actual job data or feedback reports for these examples.",
    }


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
