"""A paid result is unavailable on the second worker. No calls, orders or credentials."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sdk"))
from agentguild_ranges import Saved, context, remember, review


def example():
    # A buyer retained the hash before a handoff, after checking this fictional copy.
    shared = context(b"issuer:A|order:7|v1", b"fictional-result")
    pieces = [b"one\n", b"two\n", b"three\n"]
    index, kept = remember(shared, b"".join(pieces), [(0, 3), (4, 7), (8, 13)], mode="local")
    a, b, c = [Saved(shared, start, body) for start, body in zip((0, 4, 8), pieces)]
    return {
        "one_missing": review(kept, index, [c, a]),
        "duplicate": review(kept, index, [b, c, b, a]),
        "changed": review(kept, index, [c, a, Saved(shared, 4, b"tow\n")]),
        "all_present": review(kept, index, [b, c, a]),
        "no_prior_evidence": review("", index, [a, b, c]),
    }


if __name__ == "__main__":
    print(json.dumps(example(), indent=2))
