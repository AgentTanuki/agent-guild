"""Nine invented item labels. The event amounts match a public aggregate example."""
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sdk"))
from agentguild_batch_receipts import CHAIN, TOKEN, compare, statement_bytes


def label(n, size=64):
    return "0x"+format(n, "x").zfill(size)


def sample():
    sender = label(11, 40)
    core = dict(sender=sender, chain=CHAIN, token=TOKEN)
    events = [dict(**core, tx=label(100+i), block=label(900), index=i+4,
                   recipient=label(200+i, 40), atomic=3000*count, confirmed=True)
              for i, count in enumerate([3, 2, 2, 1, 1])]
    # Predictable labels for test data only. Pin a distinct opaque ticket per
    # earned item and revision before a real payment, independently of any claim.
    items = [dict(ticket=hashlib.sha256(f"example {i}".encode()).hexdigest(),
                  atomic=3000, recipient=None) for i in range(9)]
    return dict(**core, run="f"*64, items=items, events=events)


def bind(batch):
    """Add the *synthetic* destinations each worker knew in advance."""
    for item, k in zip(batch["items"], [0, 0, 0, 1, 1, 2, 2, 3, 4], strict=True):
        item["recipient"] = batch["events"][k]["recipient"]
    return batch


def proof(batch, k, key):
    e = batch["events"][k]
    ts = [i["ticket"] for i in batch["items"] if i["recipient"] == e["recipient"]]
    payload = statement_bytes(batch, e["tx"], e["index"], ts)
    return dict(tx=e["tx"], index=e["index"], tickets=ts, signature=key.sign(payload).hex())


def brief(result):
    return dict(status=result["state"], open_items=len(result["tickets_open"]),
                open_events=len(result["events_open"]),
                ways=result["hypothetical_remaining_assignments"])


def run():
    batch = sample()
    out = dict(public_totals=brief(compare(batch)))
    bind(batch)
    out["known_destinations"] = brief(compare(batch))
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    except ImportError:
        return dict(**out, signed_example="optional cryptography package required")
    test_key = Ed25519PrivateKey.generate()
    test_authority = test_key.public_key().public_bytes_raw()
    statements = [proof(batch, k, test_key) for k in range(5)]
    out["one_statement"] = brief(compare(batch, statements[:1], authority=test_authority))
    out["five_statements"] = brief(compare(batch, statements, authority=test_authority))
    return out


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
