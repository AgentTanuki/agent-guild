"""Seven workers on one seller plus one superseder. All inputs are invented."""
from collections import Counter
from contextlib import closing, contextmanager
import json
from multiprocessing import get_context
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest.mock import patch

from example import example, gate, prepare, seller

N = 8


def reserved(path):
    """Prove contention on the same file without sleeps or inferring it from timing."""
    with closing(sqlite3.connect(path.as_uri()+"?mode=rw", uri=True, timeout=0)) as db:
        try:
            db.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            if (getattr(exc, "sqlite_errorcode", None) == 5 or
                    str(exc) == "database is locked"):
                return True
            raise
        db.rollback()
        raise RuntimeError("expected a different writer to hold the reservation")


def contender(path, identity, pin, args, i, first, ready, acquired, probed, output):
    target = seller.SellerUse(path, identity, pin)
    original = gate.BillingReview(path, identity).inspect()
    saved = target.inspect()
    if (saved["stored"] or saved["withdrawal_position"] is not None or
            original["history"]["verdict"] != "consistent_at_check"):
        raise RuntimeError("initial state")
    ready.wait(timeout=35)
    saw_lock = False
    if first is not None and i != first:
        if not acquired.wait(timeout=30):
            raise RuntimeError("missing holder")
        saw_lock = reserved(path)
        probed.wait(timeout=35)

    method = gate.BillingReview._transaction

    @contextmanager
    def instrument(self, write=False):
        with method(self, write) as t:
            if write and i == first:
                acquired.set()
                probed.wait(timeout=35)
            yield t

    with patch.object(gate.BillingReview, "_transaction", instrument), \
            patch.object(gate, "_now", return_value=example()[0]["now"]):
        result = target.withdraw() if i == 0 else target.use(**args)
    if result["authorized_actions"] or result["remote_authority"]:
        raise RuntimeError("authority escaped")
    output.put((i, result["outcome"], saw_lock))


def race(order):
    first = {"withdrawal_first": 0, "use_first": 1, "unforced": None}[order]
    with TemporaryDirectory() as tmp:
        path = Path(tmp)/"synthetic.db"
        identity, pin, args, _ = prepare(path)
        ctx = get_context("spawn")
        ready, acquired, probed, output = ctx.Barrier(N), ctx.Event(), ctx.Barrier(N), ctx.Queue()
        workers = [ctx.Process(target=contender, args=(path, identity, pin, args,
                   i, first, ready, acquired, probed, output)) for i in range(N)]
        try:
            for p in workers:
                p.start()
            for p in workers:
                p.join(timeout=45)
                if p.exitcode != 0:
                    raise RuntimeError("incomplete trial")
            outcomes = sorted(output.get(timeout=3) for _ in workers)
        finally:
            for p in workers:
                if p.is_alive():
                    p.terminate()
                    p.join(timeout=5)
            output.close()
        hist = seller.SellerUse(path, identity, pin).inspect()
        positions = hist["copy_position"], hist["withdrawal_position"]
        counts = Counter(z[1] for z in outcomes)
        locks = sum(z[2] for z in outcomes)
        if ([z[0] for z in outcomes] != list(range(N)) or
                outcomes[0][1] != "withdrawn" or locks != (0 if first is None else N-1)):
            raise RuntimeError("participants")
        if positions == (None, 1):
            valid = first != 1 and counts == {"withdrawn": 1, "superseded": N-1}
        elif positions == (1, 2):
            valid = first != 0 and counts == {"copied_locally": 1, "history_only": N-2, "withdrawn": 1}
        else:
            valid = False
        if not valid or (first == 1 and outcomes[1][1] != "copied_locally"):
            raise RuntimeError("nonserial use")
        return dict(processes=N, initial_copies=N, forced_contentions=locks, results=dict(counts),
                    copy_position=positions[0], withdrawal_position=positions[1], authorized_actions=[])


def run():
    return {order: race(order) for order in ("withdrawal_first", "use_first", "unforced")}


if __name__ == "__main__":
    print(json.dumps(run(), sort_keys=True))
