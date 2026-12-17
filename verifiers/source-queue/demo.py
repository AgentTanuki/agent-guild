"""Compare eight local workers with one fictional request. No external action."""
from concurrent.futures import ThreadPoolExecutor
import json
from threading import Barrier
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sdk"))
import agentguild_source_queue as queue
sys.path.pop(0)

START = 2_000_000_000
STEP = 8 * 3600
END = START + 3 * STEP
JOB = b"fictional source / original-order-17"
ROUTE = b'["public","GET","https://example.invalid/jobs/17","no-body"]'
POLICY = dict(free_read_only=True, payment_disabled=True, redirects_disabled=True)
OUTAGE = dict(outcome="source_unavailable", evidence=b"HTTP 503 / temporary outage")


def example():
    saved = queue.time
    with TemporaryDirectory() as tmp:
        file = Path(tmp) / "sources.db"
        pin = queue.SourceQueue.create(file)
        now = START
        queue.time = SimpleNamespace(time_ns=lambda: now * 10**9)
        try:
            def worker():
                return queue.SourceQueue(file, pin)

            worker().register(JOB, ROUTE, stop_before=END)

            def reserve(_):
                ready.wait(timeout=20)
                try:
                    return worker().reserve(JOB, ROUTE, **POLICY)
                except queue.Hold:
                    return None

            counts = []
            with ThreadPoolExecutor(max_workers=8) as pool:
                for now in (START, START + STEP, START + 2 * STEP, END - 1):
                    ready = Barrier(8)
                    tickets = [t for t in pool.map(reserve, range(8)) if t]
                    counts.append(len(tickets))
                    for ticket in tickets:
                        worker().finish(JOB, ROUTE, ticket, **OUTAGE)
            report = worker().inspect(JOB, ROUTE)
            return dict(workers=8, reservations_by_round=counts, report=report)
        finally:
            queue.time = saved


if __name__ == "__main__":
    print(json.dumps(example(), indent=2))
