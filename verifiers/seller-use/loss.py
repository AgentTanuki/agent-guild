"""Kill only disposable child processes at the two sides of the local commit."""
import json
from multiprocessing import get_context, parent_process
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from example import example, gate, prepare, seller


def child(path, identity, pin, args, before):
    if parent_process() is None:
        raise RuntimeError("disposable child only")
    target = seller.SellerUse(path, identity, pin)
    write = seller._record

    def lost(db, now):
        write(db, now)
        if not db.in_transaction:
            raise RuntimeError("expected uncommitted write")
        os._exit(81)

    with patch.object(gate, "_now", return_value=example()[0]["now"]):
        if before:
            with patch.object(seller, "_record", lost):
                target.use(**args)
        else:
            # No value reaches the initiating process.
            if target.use(**args)["outcome"] == "copied_locally":
                os._exit(82)
    raise RuntimeError("target was not reached")


def trial(before):
    with TemporaryDirectory() as tmp:
        path = Path(tmp)/"synthetic.db"
        identity, pin, args, _ = prepare(path)
        worker = get_context("spawn").Process(target=child, args=(path, identity, pin, args, before))
        worker.start()
        worker.join(timeout=30)
        if worker.is_alive():
            worker.terminate()
            worker.join(timeout=5)
            raise RuntimeError("timeout")
        if worker.exitcode != (81 if before else 82):
            raise RuntimeError("worker did not exit at checkpoint")
        restored = seller.SellerUse(path, identity, pin)
        recovered = restored.inspect(recover=True)
        if recovered["stored"] == before or recovered["withdrawal_position"] is not None:
            raise RuntimeError("unexpected recovered state")
        # Supersede after recovery. The old, still-valid signed local input
        # must not create or re-create an effect for a late submission.
        restored.withdraw()
        with patch.object(gate, "_now", return_value=example()[0]["now"]):
            observed = restored.use(**args)["outcome"]
        latest = restored.inspect()
        if (observed != ("superseded" if before else "history_only") or
            latest["copy_position"] != recovered["copy_position"] or
                latest["withdrawal_position"] != (1 if before else 2)):
            raise RuntimeError("history changed")
        return dict(death=worker.exitcode, copied=recovered["stored"], later_request=observed,
                    withdrawal=latest["withdrawal_position"], authorized_actions=[])


if __name__ == "__main__":
    print(json.dumps(dict(before_commit=trial(True), after_commit=trial(False)), sort_keys=True))
