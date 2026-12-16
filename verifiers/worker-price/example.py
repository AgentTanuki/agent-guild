"""Print synthetic data only. No connection, feedback, purchases or live checks."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sdk"))
from agentguild_worker_price import Hold, prepare, resume

# All inputs are public, synthetic constants. Never publish a real context or pin.
CONTEXT = b"synthetic/order-1/v1"
UNTIL = 1800000030
CLOCK = dict(now=1800000025, clock_error=1)
BASE = dict(purchase=1, terms=1, authorization=1, transfer=1, settlement="confirmed",
            delivered=False, response_state="accepted_pending", job_lookup="client_key")


def encode(value):
    return json.dumps(value, separators=(",", ":"), sort_keys=True).encode("ascii")


def demo():
    def example(parent, worker, *, remove=False, pending=False, late=False):
        row = dict(BASE)
        if parent is not None:
            row["status_fee"] = parent
        if pending:
            row["refund_state"] = "wallet_pending"
        body, pin = prepare(encode({"attempts": [row]}), context=CONTEXT, valid_until=UNTIL)
        forwarded = json.loads(body)
        if remove:
            del forwarded["attempts"][0]["status_fee"]
        now = UNTIL - 1 if late else CLOCK["now"]
        case = {"original": row, "received": forwarded, "expected_digest_hex": pin.hex(),
                "local_observation": worker, "now": now}
        try:
            result = resume(encode(forwarded), context=CONTEXT, valid_until=UNTIL, now=now,
                            clock_error=CLOCK["clock_error"], expected=pin,
                            local_fees={} if worker is None else {1: worker})
            case["to_reconcile"] = json.loads(result)
        except Hold:
            case["to_reconcile"] = None
        return case

    free = "verified_free"
    paid = "may_charge"
    return {
        "synthetic": True,
        "purpose": "Check the handoff locally before advisory reconciliation.",
        "context_ascii": CONTEXT.decode(), "valid_until": UNTIL, "clock_error": CLOCK["clock_error"],
        "null_means": "Hold without sending a request. Never use the unchecked payload.",
        "cases": {
            "dropped_field": example(paid, free, remove=True),
            "parent_metered": example(paid, free),
            "worker_metered": example(free, paid),
            "different_access": example(free, None),
            "older_parent": example(None, free),
            "both_checked": example(free, free),
            "refund_pending": example(free, free, pending=True),
            "clock_margin": example(free, free, late=True),
        },
        "authorizes_payment": False, "authorizes_replay": False, "authorizes_status_read": False,
    }


if __name__ == "__main__":
    print(json.dumps(demo(), indent=2, sort_keys=True))
