"""Compare only the public, fictional card. No authority or private inputs."""
from hashlib import sha256
import json
from pathlib import Path
import sys

PIN = "21800e2fe867fce0a650ea19f9bc5492c4352f07501dd730dc06cb8a56c34768"
OFFSETS = {"exact": [0, 0], "nearest": [-500, 499], "floor": [0, 999]}
END = 20000


def need(value):
    if not value:
        raise ValueError("invalid fixture")


def tick(value):
    need(type(value) is int and -10**6 <= value <= 10**6)
    return value


def classify(matches, accept, seen, encoding, read, basis, end_rule):
    """Closed intervals on the same simulated integer millisecond clock."""
    need(basis in ("accept", "seen") and end_rule in ("<", "<="))
    need(type(encoding) is str and encoding in OFFSETS)
    need(tick(read) >= 0)
    last = END - int(end_rule == "<")
    default = "offered" if read <= last else "expired-unaccepted"
    if matches is None:
        need(accept is None and seen is None and encoding == "exact")
        return default
    need(type(matches) is bool)
    tick(accept)
    tick(seen)
    need(encoding == "exact" or seen % 1000 == 0)
    low, high = OFFSETS[encoding]
    first = max(accept, seen + low)
    final = seen + high
    need(first <= final)
    if not matches or not 0 <= accept <= last:
        return default
    # For a matched in-window acceptance, eligibility can only turn off
    # as the observation gets later. Endpoints suffice for this predicate.
    limit = read if basis == "accept" else min(read, last)
    if final <= limit:
        return "held"
    return default if first > limit else "uncertain"


def replay(data):
    need(type(data) is bytes and len(data) <= 2048 and sha256(data).hexdigest() == PIN)
    card = json.loads(data)
    need(card["fictional"] is True and card["authorized_actions"] == [] and
         card["unit"] == "ms" and card["open_inclusive"] == 0 and card["end"] == END and
         card["seen_offsets"] == OFFSETS and len(card["rows"]) == 24)
    states = []
    for row in card["rows"]:
        need(len(row) == 8)
        actual = classify(*row[:-1])
        need(row[-1] == actual)
        states.append(actual)
    return dict(card_sha256=PIN, fictional=True, decision="hold", authorized_actions=[],
                cases=len(states), states=states, matched=len(states), charges=0)


def main():
    try:
        need(len(sys.argv) == 1)
        with Path(__file__).with_name("card.json").open("rb") as f:
            result = replay(f.read(2049))
    except (ValueError, OSError):
        print('{"decision":"hold","authorized_actions":[],"reason":"unverified_card"}')
        return 2
    print(json.dumps(result, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
