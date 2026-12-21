"""Replay one fixed, fictional checkpoint comparison offline. Never authorizes a read."""
from hashlib import sha256
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "sdk"))
from agentguild_billing_handoff import billing_revision, compare_handoff
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

PUBLIC = "c40c55bbaaa1ad58aacf9bdcb3922a3fc2edfb0a5e383cd2c1281e708817c14f"
RECORD = "a75e351a55599a5a0cf25d5e234f2a1c28e0dbcdb394844cc1f29034d2392369"
PROTOCOL = "agent-guild/held-review/1"
BYTES = ("checkpoint", "card", "commitment", "ceiling", "public_key", "coordinator_key")


def require(test):
    if not test:
        raise ValueError("not the recorded comparison")


def wire(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")


def digest(data):
    return sha256(data).hexdigest()


def decode(data):
    require(type(data) is bytes and 0 < len(data) <= 32768)
    obj = json.loads(data)
    require(type(obj) is dict and wire(obj) == data)
    return obj


def read_fixture():
    def read(name):
        with (HERE / ("held-" + name + ".json")).open("rb") as source:
            return source.read(32769)
    return tuple(read(k) for k in ("session", "supplied", "review"))


def restore(session):
    state = decode(session)
    require("current" not in state)
    for name in BYTES:
        state[name] = bytes.fromhex(state[name])
    return state


def observe(case, supplied):
    facts = dict(coverage="unknown", authorized_actions=[])
    if supplied is None:
        return dict(facts, decision="hold", reason="missing_inventory")
    result = compare_handoff(**dict(case, current=supplied))
    require(all(result[k] is False for k in
                ("authorizes_read", "authorizes_payment", "authorizes_replay")))
    if result["verified_handoff"]:
        return dict(facts, decision="matches_fixture", reason=result["reason"])
    require(result["action"] == "hold")
    return dict(facts, decision="hold", reason=result["reason"])


def replay(session, supplied, review):
    # The digest and public key identify a single teaching example. No trust discovery.
    require(digest(review) == RECORD)
    doc = decode(review)
    terms = doc["terms"]
    public = Ed25519PublicKey.from_public_bytes(bytes.fromhex(PUBLIC))
    public.verify(bytes.fromhex(doc["signature"]), PROTOCOL.encode() + b"\n" + wire(terms))
    require(digest(supplied) == terms["supplied_sha256"] and
            digest(session) == terms["session_sha256"])
    case = restore(session)
    other = decode(supplied)
    require(bytes.fromhex(PUBLIC) not in (case["public_key"], case["coordinator_key"]))
    original = case["original"]
    require(original["basis"] == other["basis"] and
            original["generation"] == other["generation"] == 8 and
            len(other["deferred"]) == len(original["deferred"]) == 3)
    control = observe(case, original)
    require(control["decision"] == "matches_fixture")
    result = observe(case, other)
    require(result["decision"] == "hold" and result["reason"] == "different_local_revision")
    expected = dict(protocol=PROTOCOL, fictional=True, generation=other["generation"],
                    session_sha256=digest(session), checkpoint_sha256=digest(case["checkpoint"]),
                    commitment_sha256=digest(case["commitment"]),
                    original_revision_sha256=billing_revision(**original),
                    supplied_sha256=digest(supplied), supplied_revision_sha256=billing_revision(**other),
                    **result)
    require(wire(terms) == wire(expected))
    return dict(expected, reproduced=True, review_sha256=RECORD)


def main():
    try:
        require(len(sys.argv) == 1)
        result = replay(*read_fixture())
    except Exception:
        print(wire(dict(reproduced=False, decision="hold", reason="unverified_comparison",
                        coverage="unknown", authorized_actions=[])).decode())
        return 1
    print(wire(result).decode())
    return 0


if __name__ == "__main__":
    sys.exit(main())
