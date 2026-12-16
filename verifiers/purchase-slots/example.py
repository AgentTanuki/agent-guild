"""Fictional duplicates across eight request IDs, then one separate sample."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
import json
import sys
from tempfile import TemporaryDirectory
from threading import Barrier

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from sdk.agentguild_purchase import PurchaseJournal, Hold
from sdk.agentguild_purchase_slots import Allocation, Slot, bind


def digest(raw):
    return sha256(raw).hexdigest()


REQUEST = b"GET https://example.invalid/traffic?area=harbor"
TERMS = b"fictional Base USDC sample at 3000 atomic from seller S"
NEED = digest(b"harbor congestion index")
FIRST = Slot(NEED, 0, digest(REQUEST), digest(TERMS), "3000", 150)


def create(journal_id):
    return Allocation(digest(b"fictional principal"), digest(b"prior task"), journal_id,
                      "6000", (FIRST, replace(FIRST, sample=1)))


def match(plan, **changes):
    a = dict(trusted_digest=plan.digest(), journal_id=plan.journal, requirement=NEED,
             sample=0, request=REQUEST, terms=TERMS, atomic="3000",
             now=130, uncertainty=1, finish_by=148)
    return bind(plan, **(a | changes))


def compete(attempt_keys):
    with TemporaryDirectory() as folder:
        path = Path(folder) / "orders.db"
        identity = PurchaseJournal.create(path)
        plan = create(identity)
        start = Barrier(8)
        issued = []

        def submit(worker, sample, simultaneous=False):
            journal = PurchaseJournal(path, identity)
            # Each attempt has a different transport identifier.
            token = f"attempt/{worker}".encode()
            values = (token, REQUEST, TERMS) if attempt_keys else match(plan, sample=sample)

            async def fictional_issuer():
                issued.append(worker)
                return b"fictional/" + token

            async def discard(_):
                # No real secret or signature. Live callers need a durable vault.
                pass

            if simultaneous:
                start.wait(timeout=10)
            try:
                asyncio.run(journal.prepare(*values, issue=fictional_issuer, persist=discard))
                return 1
            except Hold:
                return 0

        with ThreadPoolExecutor(max_workers=8) as pool:
            returned = sum(pool.map(lambda n: submit(n, 0, True), range(8)))
        same = submit(8, 0)
        another = submit(9, 1)
        return dict(first_wave=returned, after_restart=same, distinct_sample=another,
                    issuer_calls=len(issued))


if __name__ == "__main__":
    print(json.dumps(dict(request_key=compete(True), planned_slot=compete(False),
                          synthetic=True, paid_atomic=0), sort_keys=True))
