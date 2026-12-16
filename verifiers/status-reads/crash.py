"""Discard one simulated worker before or after a local SQLite commit.

Run only as a standalone test. All paths, proofs and task IDs are fictional.
The failing child has one job and intentionally exits without normal cleanup.
"""
from multiprocessing import get_context, parent_process
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from consume import example, gate, plan, start


def child(path, identity, before):
    if parent_process() is None:
        raise RuntimeError("requires a disposable child")
    case, _ = example()
    target = gate.BillingReview(path, identity)
    def consume():
        return target.consume(config=plan(case), challenge=case["challenge"],
                              checkpoint=case["checkpoint"])
    with patch.object(gate, "_now", return_value=case["now"]):
        if before:
            # UPDATE completed. The transaction has not yet committed.
            with patch.object(gate, "_read_result", lambda row: os._exit(81)):
                consume()
        else:
            # COMMIT completed but the simulated worker reports nothing.
            consume()
            os._exit(82)


def trial(before):
    case, _ = example()
    with TemporaryDirectory() as folder:
        path = Path(folder)/"synthetic.db"
        identity, nonce = start(path, case)
        p = get_context("spawn").Process(target=child, args=(path, identity, before))
        p.start()
        p.join(timeout=30)
        if p.exitcode != (81 if before else 82):
            raise RuntimeError("child did not reach the intended point")
        instance = gate.BillingReview(path, identity)
        # Opening for write allows SQLite to roll back a hot journal.
        record = instance.inspect(recover=True)["history"]
        if record["recorded"] != (not before):
            raise RuntimeError("partial record")
        replay = "not_attempted"
        if not before:
            with patch.object(gate, "_now", return_value=case["now"]):
                try:
                    instance.consume(config=plan(case), challenge=nonce, checkpoint=case["checkpoint"])
                except ValueError as exc:
                    if str(exc) != "already_consumed":
                        raise
                    replay = "blocked"
                else:
                    raise RuntimeError("duplicate review")
        return dict(saved=record["recorded"], retry=replay, authorized_actions=[])


if __name__ == "__main__":
    print(json.dumps(dict(before_commit=trial(True), after_commit=trial(False)), indent=2))
