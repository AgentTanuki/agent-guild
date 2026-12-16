"""Clock uncertainty in fictional evidence. No external input, accounts or I/O."""
from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from sdk import agentguild_status as status
from sdk.agentguild_wait_clock import NS, Wait

START = 1_800_000_000
ORDER = (b"original order", b"named principal and exact lookup")
POLICY = dict(verified_free_read=True, payment_disabled=True, redirects_disabled=True)


def digest(x):
    return sha256(x).hexdigest()


def schedule(journal, worker, stop):
    return Wait(digest(b"wait/" + worker), digest(worker), digest(b"host-1/utc"),
                journal.identity, *map(digest, ORDER), START + stop, START + 60)


def run():
    with TemporaryDirectory() as folder:
        path = Path(folder) / "fictional.sqlite"
        identity = status.StatusJournal.create(path)
        owner = status.StatusJournal(path, identity)
        # The coordinator records the plans and their pins before dispatch.
        b, c = schedule(owner, b"B", 15), schedule(owner, b"C", 60)
        pins = {w.wait: w.pin() for w in (b, c)}
        with patch.object(status, "_now", return_value=START*NS):
            owner.watch(*ORDER, max_reads=1, min_interval=1, deadline=START+60)
            ticket = owner.claim(*ORDER, **POLICY)
        with patch.object(status, "_now", return_value=(START+14)*NS):
            owner.record(*ORDER, ticket, outcome="verified_result")

        def sight(plan, offset, error):
            with patch.object(status, "_now", return_value=START*NS+offset):
                observer = status.StatusJournal(path, identity)
                return plan.observe(observer, *ORDER, pin=pins[plan.wait], observer=plan.observer,
                                    clock=plan.clock, max_error_ns=error)

        def compare(plan, raw, *copies):
            # An actual coordinator retains this first digest independently.
            pin = digest(raw)
            return plan.assess([raw, *copies], pin=pins[plan.wait], sighting_pin=pin)["timing"]

        # Different counterfactual readings of the same marker, not a voting rule.
        early = sight(b, 14*NS, 0)
        edge = sight(b, 15*NS, 0)
        late = sight(b, 16*NS, NS)
        long = sight(c, 15*NS, NS)
        with patch.object(status, "_now", return_value=(START+16)*NS):
            reads = owner.inspect(*ORDER)["reads"]
        return {
            "written_14_B_sees_15_exact": compare(b, edge),
            "B_sees_14_error_1": compare(b, sight(b, 14*NS, NS)),
            "B_sees_14_error_under_1": compare(b, sight(b, 14*NS, NS-1)),
            "B_sees_16_error_1": compare(b, late),
            "B_unknown_error": compare(b, sight(b, 14*NS, None)),
            "B_two_copies_differ": compare(b, early, edge),
            "C_sees_15_error_1": compare(c, long),
            "reservations": reads, "calls_sent": 0, "authorized_actions": [],
        }


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
