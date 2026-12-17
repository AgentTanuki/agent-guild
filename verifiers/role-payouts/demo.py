"""One fictional CSV question. The plan and observations here are both invented."""
from hashlib import sha256
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sdk"))
from agentguild_role_payouts import PLAN, PAID, compare


def fictional():
    raw = Path(__file__).with_name("example.csv").read_bytes()
    header, *rows = raw.splitlines()
    if header != b"job,role,units,agreed,observed" or len(rows) != 6:
        raise ValueError("example")
    plan = [PLAN]
    received = [PAID]
    for item in rows:
        job, role, units, original, observed = item.split(b",")
        plan.append(b",".join((b"7", job, role, original, units)))
        received.append(b",".join((b"7", job, role, observed, units, job, role)))
    return b"\n".join(plan) + b"\n", b"\n".join(received) + b"\n"


def examples():
    plan, paid = fictional()
    # This is a fictional control. In use the protected digest must come
    # independently from the buyer before reviewing any delivery.
    digest = sha256(plan).hexdigest()
    fixed = paid.replace(b"7,1,1,22,", b"7,1,1,21,").replace(b"7,2,1,21,", b"7,2,1,22,")
    both_wrong = plan.replace(b"7,1,1,21,", b"7,1,1,22,").replace(b"7,2,1,22,", b"7,2,1,21,")
    return dict(swap=compare(plan, paid, digest), corrected=compare(plan, fixed, digest),
                changed_plan=compare(both_wrong, paid, digest),
                lost_reference=compare(both_wrong, paid, sha256(both_wrong).hexdigest()))


if __name__ == "__main__":
    print(json.dumps(examples(), sort_keys=True, indent=2))
