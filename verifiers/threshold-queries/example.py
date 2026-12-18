"""Fictional example. No payment or remote service."""
from hashlib import sha256
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sdk"))
import agentguild_threshold_queries as T

PLAN = b"scope,job,role,recipient,units\n1,7,1,3,8\n1,8,1,3,6\n"
EVENTS = (b"scope,receipt,position,recipient,units\n"
          b"1,11,0,3,5\n1,12,0,3,5\n1,13,1,3,4\n")
ASK = dict(target=[7, 1], eligible=[[11, 0], [12, 0]], threshold="6",
           context_sha256=sha256(b"fictional scope and cutoff").hexdigest())
QUOTES = [["job", 7, 1, "5"], ["entry", 11, 0, 7, 1, "1"], ["entry", 12, 0, 7, 1, "1"],
          ["entry", 13, 1, 8, 1, "1"], ["event", 13, 1, "3"], ["all", "7"]]


def run():
    pin = T.question(PLAN, EVENTS, **ASK)
    opts = dict(**ASK, question_sha256=pin, offers=QUOTES, fee_cap="1")
    report = T.review(PLAN, EVENTS, **opts)
    print(json.dumps(report, sort_keys=True))
    if report.get("selection") != [["entry", 13, 1, 8, 1, "1"]]:
        raise RuntimeError("no matching request")
    # A fictional trusted report assigns three of the last four units to job 8.
    # Job 7 then had 8 - (4 - 3) = 7 units from the first two transfers.
    answer = T.review(PLAN, EVENTS, **opts, request_sha256=report["request_sha256"],
                      answers=[[13, 1, 8, 1, "3"]])
    print(json.dumps(answer, sort_keys=True))


if __name__ == "__main__":
    run()
