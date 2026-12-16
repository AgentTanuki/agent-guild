"""A single local copy of a fictional status. The clock and secrets are test fixtures."""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "status-reads"))
from consume import change, example, gate, plan, start, tag
import agentguild_seller_use as seller


def prepare(path, *, install=True, until=None, override=None):
    case, _ = example()
    identity, challenge = start(path, case)
    journal = gate.BillingReview(path, identity)
    p = dict(schema=seller._SCHEMA, identity=identity, order=case["order"],
             seller=case["seller"], worker=case["workers"][0], request=tag("seller demonstration"),
             until=until if until is not None else case["now"]+5, fixture="waiting")
    p.update(override or {})
    pin = seller.policy_pin(p)
    owner = seller.SellerUse(path, identity, pin)
    args = dict(worker=p["worker"], request=p["request"], challenge=challenge,
                config=plan(case), checkpoint=case["checkpoint"])
    with patch.object(gate, "_now", return_value=case["now"]):
        history = journal.consume(config=args["config"], challenge=challenge, checkpoint=args["checkpoint"])
        if history["verdict"] != "consistent_at_check":
            raise RuntimeError("fixture rejected")
        if install:
            owner.install(p)
    return identity, pin, args, p


def trial(label):
    case, data = example()
    with TemporaryDirectory() as tmp:
        path = Path(tmp)/"exercise.db"
        identity, pin, args, _ = prepare(path)
        owner = seller.SellerUse(path, identity, pin)
        journal = gate.BillingReview(path, identity)
        before = journal.inspect()["history"]
        with patch.object(gate, "_now", return_value=case["now"]):
            if label == "superseded":
                owner.withdraw()
            else:
                change(journal, case, data, label)
            result = owner.use(**args)
        return dict(past=before["verdict"], result=result["outcome"],
                    history=owner.inspect(), authorized_actions=[])


if __name__ == "__main__":
    print(json.dumps({k: trial(k) for k in ("unchanged", "superseded", "queued",
                   "added_and_removed", "worker_added")}, indent=2))
