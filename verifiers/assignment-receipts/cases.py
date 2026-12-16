"""Fictional inputs. Show the count and three dated states."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sdk"))
from agentguild_assignments import Observation, review


def row(slot, at=101, worker="W", issuer="I", coordinator="C", terms="T",
        kind="accepted", result=None):
    return Observation(issuer, coordinator, slot, worker, at, kind, terms, result)


A = row("A")
PAIRS = (
    (A, row("A", 149)),
    (A, row("B", 149)),
    (A, row("A", 149, worker="X")),
    (A, row("A", 149, coordinator="D")),
    (A, row("A", 149, issuer="J")),
    (row(None), row(None, 149)),
    (A, row("A", 149, terms="U")),
)
MISS = row("A", 149, kind="miss")
RETURN = row("A", 151, kind="delivered", result="D")
LATER_MISS = row("A", 155, kind="miss")


def example():
    values = [review(p)["accepted_units"] for p in PAIRS]
    trail = [A, MISS, RETURN, LATER_MISS]
    states = []
    for n in range(2, 5):
        checked = review(trail[:n])
        g, = checked["groups"]
        states.append([checked["accepted_units"], g["delivery"],
                       [r.seen for r in g["observations"] if r.kind == "miss"]])
    return {"accepted_units": values, "states": states}


if __name__ == "__main__":
    import json
    print(json.dumps(example(), separators=(",", ":")))
