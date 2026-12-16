"""Reproduce the fictional order, time and roster controls with public data."""
from hashlib import sha256
import json

from batch_example import HERE, START, ZERO, local
from agentguild_completion import compare_completion


def wire(d):
    return json.dumps(d, sort_keys=True, separators=(",", ":")).encode()


def tag(label):
    return sha256(label.encode()).hexdigest()


def setup():
    data = json.loads((HERE / "completion-example.json").read_bytes())
    args = local()
    args["last_possible_settlement_local"] = args.pop("settlement_by")
    return dict(args, card=ZERO, public_key=bytes.fromhex(data["public_key"]),
                workers=data["workers"], revision=data["revision"],
                ceiling=wire(data["ceiling"]), commitment=wire(data["commitment"]))


def cases():
    saved = setup()
    members = saved["rows"]
    workers = saved["workers"]
    later = json.loads(ZERO)
    later["status_fee"]["valid_until"] = START + 150
    extra = dict(order=tag("order 3"), status_binding=tag("status 3"), quoted_atomic="50")
    start_late = dict(now=START+118, last_possible_settlement_local=START+122)
    return {
        "known_finish_118": {},
        "known_finish_119": dict(last_possible_settlement_local=START+119),
        "start_118": start_late,
        "start_118_later_card": dict(start_late, card=wire(later), session_until=START+150,
                                     trusted_until=START+150),
        "estimated_finish": dict(last_possible_settlement_local=None),
        "ceiling_only": dict(commitment=None),
        "add_order": dict(rows=[*members, extra]),
        "add_worker": dict(workers=[*workers, tag("new worker")]),
        "change_revision": dict(revision=tag("new revision")),
        "same_scope": dict(rows=members[::-1], workers=workers[::-1]),
    }


def replay():
    saved = setup()
    return {label: compare_completion(**(saved | change)) for label, change in cases().items()}


if __name__ == "__main__":
    print(json.dumps(replay(), indent=2))
