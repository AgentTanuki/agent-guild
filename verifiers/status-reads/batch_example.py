"""Fictional data only. No RPC, HTTP request or payment credentials."""
import json
from fee_cards import HERE, WINDOW
from agentguild_batch_terms import compare_batch, quote_budget

S = json.loads((HERE / "batch-example.json").read_bytes())
ZERO, UNKNOWN = (HERE / "fee-cards.jsonl").read_bytes().splitlines()
ABSENT = b'{"status_idempotent":true}'
START = 1800000000
CEILING = json.dumps(S["document"]).encode()


def local():
    member = S["context"]["rows"][0]
    return dict(**WINDOW, **S["context"], order=member["order"],
                status_binding=member["status_binding"], public_key=bytes.fromhex(S["public_key"]),
                settlement_by=START+118, ceiling_trusted_until=START+150)


def example():
    def case(card=ZERO, cap=None, **changes):
        return compare_batch(card, cap, **(local() | changes))

    return {
        "no_batch_terms": {
            "zero": case(), "explicit_unknown": case(UNKNOWN), "missing_fee": case(ABSENT),
            "last_second": case(now=START+55), "changed_balance": case(meter="changed"),
            "unobserved_balance": case(meter="unknown"),
        },
        "with_batch_terms": {
            "settle_118": case(cap=CEILING),
            "settle_119": case(cap=CEILING, settlement_by=START+119),
            "no_known_deadline": case(cap=CEILING, settlement_by=None),
        },
        "original_quotes": quote_budget(S["context"]["rows"], gross_limit_atomic="22000",
                                        other_reserved_atomic="0", additional_max_atomic="0"),
    }


if __name__ == "__main__":
    print(json.dumps(example(), indent=2))
