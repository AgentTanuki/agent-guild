"""Eight processes race to record ONE review of synthetic local evidence.
The fixed clock and nonce below exist only to reproduce the pinned public fixture.
"""
import json
from multiprocessing import get_context
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from handoff import compare_handoff, example, tag
import agentguild_billing_review as gate


def plan(case):
    return {k:v for k,v in case.items() if k not in
            {"current", "challenge", "requested_at", "now", "checkpoint"}}


def start(path, case):
    with patch.object(gate, "_now", return_value=case["requested_at"]), \
            patch.object(gate.secrets, "token_hex", side_effect=[tag("demo"), case["challenge"]]):
        identity, challenge = gate.BillingReview.create(path, plan(case))
    return identity, challenge


def change(owner, case, data, label):
    def edit(entry, workers):
        return owner.replace(expected_revision=owner.inspect()["revision"],
                             basis=entry["basis"], deferred=entry["deferred"], workers=workers)

    if label == "queued":
        edit(data["states"]["queued_after_signing"], case["workers"])
    elif label == "added_and_removed":
        edit(data["states"]["queued_after_signing"], case["workers"])
        edit(case["original"], case["workers"])
    elif label == "worker_added":
        edit(case["original"], case["workers"]+[tag("late worker")])
    elif label != "unchanged":
        raise ValueError("unknown scenario")


def attempt(path, identity, barrier, out):
    case, _ = example()
    owner = gate.BillingReview(path, identity)
    with patch.object(gate, "_now", return_value=case["now"]):
        barrier.wait(timeout=40)
        try:
            item = owner.consume(config=plan(case), challenge=case["challenge"],
                                 checkpoint=case["checkpoint"])
        except ValueError as exc:
            if str(exc) != "already_consumed":
                raise
            out.put("already_consumed")
        else:
            out.put(item["verdict"])


def race(label, count=8):
    case, data = example()
    with TemporaryDirectory() as folder:
        path = Path(folder)/"one.sqlite"
        identity, _ = start(path, case)
        journal = gate.BillingReview(path, identity)
        # All eight have a stale but correctly signed independent copy.
        if not compare_handoff(**case)["verified_handoff"]:
            raise ValueError("control")
        with patch.object(gate, "_now", return_value=case["now"]):
            change(journal, case, data, label)
        ctx = get_context("spawn")
        barrier, output = ctx.Barrier(count), ctx.Queue()
        workers = [ctx.Process(target=attempt, args=(path,identity,barrier,output))
                   for _ in range(count)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=65)
        if any(p.exitcode != 0 for p in workers):
            raise RuntimeError("incomplete race")
        results = [output.get(timeout=3) for _ in workers]
        history = gate.BillingReview(path, identity).inspect()
        verdict = history["history"]["verdict"]
        if results.count("already_consumed") != count-1 or results.count(verdict) != 1:
            raise RuntimeError("more or fewer than one review")
        return dict(earlier_copy_passed=True, processes=count,
                    stored=verdict, already_consumed=count-1,
                    generation=history["generation"], authorized_actions=[])


def run():
    return {k:race(k) for k in ("unchanged","queued","added_and_removed","worker_added")}


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
