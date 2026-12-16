"""A fictional worker with three prepaid credits. Run offline from any directory."""
from hashlib import sha256
import json
from pathlib import Path
import sys

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "sdk"))
from agentguild_prepaid import audit, screen, _domain
from agentguild_status_terms import binding, parse

START = 1_800_000_000
SAMPLE = HERE / "prepaid.json"
TERMINAL = b'{"job":"fictional","revision":1,"state":"complete"}'


def digest(b):
    return sha256(b).hexdigest()


def code():
    return binding(seller=b"demo.invalid", principal=b"example-account", order=b"example-order",
                   status_id=b"example-client-key", target=b"/v1/job/status?version=1",
                   quote_digest=sha256(b"illustrative original quote").digest())


def envelope(key, kind, fields):
    return dict(fields=fields, signature=key.sign(_domain(kind, fields)).hex())


def build(key, repeated):
    """Create a fresh local test pair. Private signing material is never serialized."""
    repeat = 0 if repeated == "free_same_revision" else 1
    fee = dict(unit="prepaid_credit", credits_per_read=1, terminal_repeat=repeated,
               after_expiry="unavailable", other_charges="none")
    p = dict(v=1, method="GET", key="client_key", access="session", binding_sha256=code(),
             ledger_sha256=digest(b"fictional ledger"), status_fee=fee, status_idempotent=True,
             terminal_immutable=True, starts_at=START, expires_at=START+60)
    pin = digest(_domain("policy", p))
    receipts = []
    for i, cost in enumerate((1, repeat)):
        row = dict(policy_sha256=pin, read_sha256=digest(("read-%d" % i).encode()),
                   state="terminal", terminal_sha256=digest(TERMINAL), sequence=41+i, at=START+10+i,
                   cap_credits=cost, credits_debited=cost, balance_before=3-i, balance_after=3-i-cost)
        receipts.append(envelope(key, "receipt", row))
    return dict(policy=envelope(key, "policy", p), receipts=receipts)


def pack(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode("ascii")


def pins(pub, pin, *, repeat_cap=0):
    return dict(public_key=pub, binding_sha256=code(), ledger_sha256=digest(b"fictional ledger"),
                policy_sha256=pin, starting_balance=3, prior_sequence=40, terminal_bytes=TERMINAL,
                reads=[[digest(b"read-0"), 1], [digest(b"read-1"), repeat_cap]])


def samples():
    key = Ed25519PrivateKey.generate()
    zero = build(key, "free_same_revision")
    priced = build(key, "charged_each_read")
    return dict(synthetic=True, signer=key.public_key().public_bytes_raw().hex(),
                free=zero, priced=priced)


def check():
    sample = parse(SAMPLE.read_bytes())
    public = bytes.fromhex(sample["signer"])
    report = {}
    for name, cost in [("free", 0), ("priced", 1)]:
        data = sample[name]
        # For this fixture alone all pins are public. A buyer keeps its own.
        pin = digest(_domain("policy", data["policy"]["fields"]))
        options = pins(public, pin, repeat_cap=cost)
        result = audit(pack(data), **options)
        if result.get("credits_debited") != [1, cost] or result.get("balance_after") != 2-cost:
            raise ValueError("receipt check failed")
        report[name] = result
    report["priced_with_zero_cap"] = audit(pack(sample["priced"]), **pins(public, pin))
    report["unknown"] = screen(dict(status_idempotent=True))
    if report["priced_with_zero_cap"]["state"] != "hold" or report["unknown"]["action"] != "hold":
        raise ValueError("control failed")
    return report


if __name__ == "__main__":
    print(json.dumps(check(), indent=2))
