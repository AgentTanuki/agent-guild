"""Three workers share a single fictional free check. No request is sent."""
from pathlib import Path
import json
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from sdk import agentguild_status as status

NS = 1_000_000_000
START = 1_800_000_000
ORDER = b"fabricated-order", b"fictional-buyer-and-task"
POLICY = dict(verified_free_read=True, payment_disabled=True, redirects_disabled=True)


def run():
    now = START
    with TemporaryDirectory() as folder, patch.object(status, "_now", lambda: now * NS):
        file = Path(folder)/"status.sqlite"
        pin = status.StatusJournal.create(file)
        owner = status.StatusJournal(file, pin)
        owner.watch(*ORDER, max_reads=1, min_interval=1, deadline=START+60)
        ticket = owner.claim(*ORDER, **POLICY)

        def read(stop):
            j = status.StatusJournal(file, pin)
            return j.wait_plan(*ORDER, stop_at=START+stop)

        # Two workers check their local deadlines. Neither inherits a ticket.
        now = START+15
        short = read(15)
        long = read(60)
        now = START+30
        # Synthetic verified output saved by the original worker.
        owner.record(*ORDER, ticket, outcome="verified_result")
        later = read(15)
        return dict(at_15=[short["decision"], long["decision"]],
                    at_30=[later["decision"], read(60)["decision"]],
                    reserved=later["reserved_reads"], sent=0, spent=0)


if __name__ == "__main__":
    print(json.dumps(run(), separators=(",", ":")))
