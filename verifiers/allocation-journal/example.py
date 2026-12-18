"""One synthetic payment, two jobs, ephemeral keys and temporary journals."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sdk"))
import agentguild_allocation_journal as j


def public(key):
    return key.public_key().public_bytes_raw().hex()


def context():
    payer, custodian = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    terms = dict(event=dict(ledger="1"*64, transaction="2"*64, position=0), recipient="3"*64,
                 asset="4"*64, terms="5"*64, total="50",
                 jobs=[dict(job="a"*64, cap="50"), dict(job="b"*64, cap="30")],
                 payer=public(payer), custodian=public(custodian))
    return terms, payer, custodian


def split(review):
    return [dict(job="a"*64, units=str(review)), dict(job="b"*64, units=str(50-review))]


def sign(terms, key, review):
    # Demonstration only. Never sign a proposal without checking its authority,
    # evidence, exact allocations and event against your own records.
    body = j.signing_bytes(j.wire(terms), j.wire(split(review)), public(key))
    return j.wire(dict(statement=json.loads(body), signature=key.sign(body).hex()))


def demo():
    terms, payer, custodian = context()
    raw = j.wire(terms)
    event = j.wire(terms["event"])
    full_review = sign(terms, payer, 50)
    full_research = sign(terms, custodian, 20)
    together = j.compare(raw, [full_review, full_research])
    corroboration = j.compare(raw, [full_review, sign(terms, custodian, 50)])
    with TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        local = []
        for k, item in enumerate([full_review, full_research]):
            path = root / f"view-{k}"
            identity = j.provision(path)
            j.observe(path, identity, raw, item)
            local.append(j.status(path, identity, event)["reason"])
        path = root / "shared"
        identity = j.provision(path)
        work = [full_review, full_research]*32
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda x: j.observe(path, identity, raw, x), work))
        counts = Counter(r["reason"] for r in results)
        end = j.status(path, identity, event)
        replay = j.observe(path, identity, raw, full_review)
        if (counts["first_observation"] != 1 or not counts["conflict"] or
                counts.keys() - {"first_observation", "repeat_observation", "conflict"} or
                any(r["decision"] != "hold" or r["credit_units"] is not None for r in results) or
                end["reason"] != "conflict" or replay["reason"] != "conflict"):
            raise RuntimeError("local comparison unavailable")
    return dict(protocol=j.PROTOCOL, synthetic=True, payment_units=50, incompatible_claims=[50, 30],
                naive_combined_units=80, separate_journals=local, shared_journal=end["reason"],
                mixed_sample=together["reason"], two_signers_same_split=corroboration["allocations"],
                submissions=len(work), threads=8, first_observations=counts["first_observation"],
                state_after_replay=replay["reason"], credit_units=None, decision="hold",
                authorized_actions=[], fees=0, external_requests=0)


if __name__ == "__main__":
    print(json.dumps(demo(), sort_keys=True))
