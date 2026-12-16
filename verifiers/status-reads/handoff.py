"""Reproduce the same-price, newly queued work counterexample offline."""
from copy import deepcopy
from hashlib import sha256
import json

from completion import HERE, START, setup, tag, wire
from agentguild_batch_terms import signing_bytes
from agentguild_completion import completion_bytes, compare_completion
from agentguild_billing_handoff import billing_revision, checkpoint_bytes, compare_handoff


def generate():
    """Generate fictional public vectors with two disposable keys, never saved."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
    provider, coordinator = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()

    def public(key):
        return key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw).hex()

    def operation(k):
        return {"id": tag("op " + str(k)), "revision": tag("terms " + str(k))}

    first = {"basis": tag("base contract"), "generation": 7,
             "deferred": [operation(1), operation(2)]}
    added = dict(first, generation=8, deferred=[*first["deferred"], operation(3)])
    states = {
        "same": first,
        "queued_after_signing": added,
        "queued_without_counter_bump": dict(added, generation=7),
        "removed": dict(first, deferred=[operation(1)]),
        "replaced": dict(first, deferred=[operation(1), operation(3)]),
        "changed_terms": dict(first, deferred=[operation(1), dict(operation(2), revision=tag("v2"))]),
        "added_then_removed": dict(first, generation=9),
        "moved_basis": dict(first, basis=tag("new contract")),
    }
    base = setup()
    cap = json.loads(base["ceiling"])
    cap["signature"] = provider.sign(signing_bytes(cap["terms"], cap["binding_sha256"])).hex()
    terms = dict(json.loads(base["commitment"])["terms"],
                 ceiling_sha256=sha256(wire(cap)).hexdigest(),
                 revision_sha256=billing_revision(**first))
    commitment = {"terms": terms, "signature": provider.sign(completion_bytes(terms)).hex()}
    nonce = tag("fictional challenge")
    answers = {}

    def sign(label, **changes):
        receipt = dict(challenge=nonce, observed_at=START+54,
                       commitment_sha256=sha256(wire(commitment)).hexdigest(),
                       workers_sha256=terms["workers_sha256"],
                       revision_sha256=terms["revision_sha256"])
        receipt.update(changes)
        answers[label] = {"terms": receipt, "signature":
                          coordinator.sign(checkpoint_bytes(receipt)).hex()}

    for name, state in states.items():
        sign(name, revision_sha256=billing_revision(**state))
    sign("other_worker", workers_sha256=tag("other"))
    sign("old", observed_at=START+51)
    sign("future", observed_at=START+56)
    sign("other_commitment", commitment_sha256=tag("other"))
    return dict(synthetic=True, states=states, checkpoints=answers, ceiling=cap,
                commitment=commitment, challenge=nonce, public_key=public(provider),
                coordinator_key=public(coordinator))


def example(doc=None):
    doc = doc or json.loads((HERE / "handoff-example.json").read_bytes())
    state = doc["states"]["same"]
    case = setup()
    case.pop("revision")
    case.update(ceiling=wire(doc["ceiling"]), commitment=wire(doc["commitment"]),
                public_key=bytes.fromhex(doc["public_key"]),
                coordinator_key=bytes.fromhex(doc["coordinator_key"]),
                original=deepcopy(state), current=deepcopy(state), challenge=doc["challenge"],
                requested_at=START+53, max_age=3, checkpoint=wire(doc["checkpoints"]["same"]))
    return case, doc


def changes(doc):
    s, answers = doc["states"], doc["checkpoints"]
    same, later = s["same"], s["queued_after_signing"]
    out = {k: dict(current=s[k], checkpoint=wire(answers[k])) for k in s}
    out.update({k: dict(checkpoint=wire(answers[k])) for k in answers if k not in s})
    out.update(
        reordered=dict(current=dict(same, deferred=same["deferred"][::-1])),
        stale_caller=dict(checkpoint=wire(answers["queued_after_signing"])),
        stale_coordinator=dict(current=later),
        no_checkpoint=dict(checkpoint=None),
        unsigned=dict(checkpoint=wire({"terms": answers["same"]["terms"]})),
        unsigned_change=dict(checkpoint=wire(dict(answers["same"],
                                             terms=answers["queued_after_signing"]["terms"]))),
        stale_nonce=dict(challenge=tag("next challenge")),
        expired_request=dict(requested_at=START+51),
        no_operation_inventory=dict(current=None),
        wrong_frozen_set=dict(original=later),
        estimate_only=dict(last_possible_settlement_local=None),
    )
    return out


def earlier(case, revision):
    fields = ("coordinator_key", "original", "current", "challenge", "requested_at",
              "max_age", "checkpoint")
    return compare_completion(revision=revision, **{k: v for k, v in case.items() if k not in fields})


def replay(doc=None):
    case, doc = example(doc)
    results = {k: compare_handoff(**(case | patch)) for k, patch in changes(doc).items()}
    old = {name: earlier(case, billing_revision(**doc["states"][name]))
           for name in ("same", "queued_after_signing")}
    return dict(earlier_with_caller_revision=old, with_signed_handoff=results)


if __name__ == "__main__":
    print(json.dumps(replay(), indent=2))
