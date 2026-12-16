"""Aggregate reanalysis of the public SavoryTuna / Claude research snapshot.

CC BY 4.0 attribution and scope are in README.md. Independent implementation
with other-item, other-sender and time controls. Python 3.10+, offline.
"""
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path
import re
import sys

TRAIN = "a1bca070ef784ad5fcf7e0ed9f3b601d8c536e3ba395c5fc2145253ab53dee1b"
WORDS = re.compile("[a-z']+")
MODES = ("original", "other_senders", "other_items", "other_items_and_senders")


def require(ok, label):
    if not ok:
        raise ValueError(label)


def archive(data):
    require(type(data) is bytes and sha256(data).hexdigest() == TRAIN, "expected December 5 snapshot")
    rows = json.loads(data)
    require(len(rows) == 50862 and len({z["id"] for z in rows}) == len(rows), "archive count")
    return [(tuple(z["_on"]), z["agentId"], z["body"]) for z in rows]


def grams(s):
    tokens = WORDS.findall(s.lower())
    return [" ".join(tokens[i:i+8]) for i in range(len(tokens)-7)]


def build(rows):
    """A bit represents a sender. Multiple occurrences from one sender count once."""
    actors = {a: 1 << i for i, a in enumerate(sorted({r[1] for r in rows}))}
    by_item = defaultdict(list)
    global_senders = {}
    for item, actor, body in rows:
        by_item[item].append((actor, body))
        for g in set(grams(body)):
            global_senders[g] = global_senders.get(g, 0) | actors[actor]
    # A phrase with <5 witnesses can never enter a stricter control.
    seen = {g: m for g, m in global_senders.items() if m.bit_count() >= 5}
    del global_senders
    # For each phrase, which senders used it on at least two distinct items?
    once = defaultdict(int)
    several = defaultdict(int)
    local = {}
    for item, comments in by_item.items():
        here = defaultdict(int)
        for actor, body in comments:
            for g in set(grams(body)):
                if g in seen:
                    here[g] |= actors[actor]
        local[item] = dict(here)
        for g, mask in here.items():
            several[g] |= once[g] & mask
            once[g] |= mask
    return actors, seen, local, dict(several)


def flags(model, row):
    actors, seen, local, several = model
    item, actor, body = row
    other = ~actors.get(actor, 0)
    here = local.get(item, {})
    positions = grams(body)
    n = len(positions)
    count = [0]*4
    for g in positions:
        all_senders = seen.get(g, 0)
        if not all_senders:
            continue
        # Exclude those seen ONLY on this item. A sender who used this
        # phrase on this and another item still contributes on the latter.
        outside = (all_senders & ~here.get(g, 0)) | several.get(g, 0)
        count[0] += 1
        count[1] += (all_senders & other).bit_count() >= 5
        count[2] += outside.bit_count() >= 5
        count[3] += (outside & other).bit_count() >= 5
    return [n > 0 and hits*10 >= 3*n for hits in count]


def historical(rows):
    model = build(rows)
    per_actor = Counter(a for item, a, body in rows)
    matched = [Counter() for _ in MODES]
    for row in rows:
        for table, match in zip(matched, flags(model, row)):
            table[row[1]] += match
    groups = [{a for a, n in per_actor.items() if n >= 20 and 2*counts[a] >= n}
              for counts in matched]
    result = {}
    for name, group, counts in zip(MODES, groups, matched):
        require(group <= groups[0], "a stricter subset cannot add members")
        attributed = sum(per_actor[a] for a in group)
        direct = sum(counts.values())
        overlap = sum(counts[a] for a in group)
        result[name] = dict(direct_matches=direct, senders=len(group),
                            all_from_senders=attributed, both=overlap,
                            sender_only=attributed-overlap, wording_only=direct-overlap,
                            neither=len(rows)-attributed-direct+overlap,
                            fewer_senders=len(groups[0]-group))
    return dict(comments=len(rows), senders=len(per_actor), cases=result), model, groups[0]


def verify_history(data):
    rows = archive(data)
    results, model, selected = historical(rows)
    ref = results["cases"]["original"]
    require((ref["senders"], ref["all_from_senders"]) == (52, 47554), "paper result")
    return results, model, selected


if __name__ == "__main__":
    require(len(sys.argv) == 2, "compare.py LOCAL_SNAPSHOT_COMMENTS_JSON")
    file = Path(sys.argv[1])
    require(file.is_file() and file.stat().st_size == 53922667, "snapshot size")
    print(json.dumps(verify_history(file.read_bytes())[0], indent=2))
