"""A fictional local coordinator. Keep all rows, mappings and hashes private."""
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sdk"))
import agentguild_allocation_queries as Q

PLAN = (b"scope,job,role,recipient,units\n"
        b"1,10,1,8,7\n1,10,2,8,9\n")
EVENTS = (b"scope,receipt,position,recipient,units\n"
          b"1,4,0,8,6\n1,4,1,8,10\n")
SPLITS = (b"scope,receipt,position,job,role,units\n"
          b"1,4,0,10,1,2\n1,4,0,10,2,4\n"
          b"1,4,1,10,1,5\n1,4,1,10,2,5\n")
CONTEXT = "7e" * 32  # Placeholder. Bind the authenticated scope and alias maps in production.
OFFERS = [["job", 10, 1, "4"], ["event", 4, 1, "2"], ["all", 0, 0, "8"]]
ANSWER = (b"scope,receipt,position,job,role,units\n"
          b"1,4,1,10,1,5\n1,4,1,10,2,5\n")


def example():
    # Issuance. Store the two pins independently of the tables.
    protected = Q.seal(PLAN, EVENTS, SPLITS, CONTEXT)
    # Recovery. The full table has been lost but its incidence list survived.
    fixed = dict(**protected, context_sha256=CONTEXT, offers=OFFERS, fee_cap="3")
    request = Q.recover(PLAN, EVENTS, **fixed)
    check = Q.recover(PLAN, EVENTS, answers=ANSWER, **fixed)
    return dict(first=request, second=check)


if __name__ == "__main__":
    print(json.dumps(example(), indent=2, sort_keys=True))
