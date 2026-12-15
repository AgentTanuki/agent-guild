"""Separate a correct result from a claim about who produced it.

Local reference cases for Azuland's three binary-code tasks, with no submission,
credentials or network. These examples reuse published mathematics. See README.
"""
import argparse
import hashlib
import itertools
import json
from pathlib import Path
import re

SPECS = {"ecc-16-d4": (16, 4, 2048), "ecc-17-d3": (17, 3, 6144), "ecc-24-d6": (24, 6, 16384)}
ROLES = ("result_validity", "external_participation")
HERE = Path(__file__).with_name("code_cases.json")


def need(ok, reason):
    if not ok:
        raise ValueError(reason)


def summarize(subject, reviews):
    """One result hash, one verdict per scope. Caller must verify signatures first.

    This proposed field is absent from the original review format. Never infer
    scope from the verdict label or the key. Only consume a checked binding.
    """
    need(type(subject) is str and re.fullmatch("[a-f0-9]{64}", subject), "subject")
    need(type(reviews) is list and len(reviews) <= 64, "reviews")
    votes = {name: set() for name in ROLES}
    for row in reviews:
        need(type(row) is dict and set(row) == {"subject", "verdict", "verdict_scope"},
             "unscoped or ambiguous")
        need(row["subject"] == subject and row["verdict_scope"] in ROLES and
             row["verdict"] in ("pass", "fail"), "wrong subject, scope or decision")
        votes[row["verdict_scope"]].add(row["verdict"])
    states = {name: "unreviewed" if not v else next(iter(v)) if len(v) == 1 else "conflict"
              for name, v in votes.items()}
    return dict(subject=subject, reported=states, proves_payment=False, authorizes_retry=False)


def cosets(n, rows, leaders):
    need(all(type(a) is int and 0 <= a < (1 << n) for a in rows + leaders), "bit width")
    space = [0]
    for vector in rows:
        space += [x ^ vector for x in space]
    return sorted(v ^ offset for offset in leaders for v in space)


def hamming16():
    # Positions 1..15 record their binary addresses in the check equations.
    # Position 0 enforces total even parity.
    def word(x):
        v = 0
        parity_bits = 0
        for pos in range(1, 16):
            if pos & (pos - 1):
                if x & 1:
                    v |= 1 << pos
                    parity_bits ^= pos
                x >>= 1
        for i in (1, 2, 4, 8):
            if parity_bits & i:
                v |= 1 << i
        return v | (v.bit_count() & 1)
    return sorted(word(i) for i in range(2048))


def integers(task, cases):
    if task == "ecc-16-d4":
        return hamming16()
    if task == "ecc-17-d3":
        rows, offsets = cases["basis_17"], cases["leaders_17"]
        need(len(rows) == 4 and len(offsets) == 384, "coset sizes")
        return cosets(17, rows, offsets)
    need(task == "ecc-24-d6" and len(cases["linear_24"]) == 14, "unknown task")
    return cosets(24, cases["linear_24"], [0])


def minimum(task, values):
    """Prove the advertised lower bound using disjoint Hamming balls.

    For even distances require constant parity first. Delete one coordinate,
    prove distance >= d-1, then lift using parity. Find a pair at exactly d.
    """
    n, d, count = SPECS[task]
    need(len(values) == count and all(type(v) is int and 0 <= v < 1 << n for v in values),
         "shape")
    drop = int(d % 2 == 0)
    if drop:
        need(len({v.bit_count() % 2 for v in values}) == 1, "parity")
    radius = (d - drop - 1) // 2
    occupied = bytearray(1 << (n - drop))
    masks = [sum(1 << bit for bit in group) for k in range(radius + 1)
             for group in itertools.combinations(range(n - drop), k)]
    for v in values:
        center = v >> drop
        for mask in masks:
            index = center ^ mask
            if occupied[index]:
                raise ValueError("overlapping balls")
            occupied[index] = 1
    need(any((values[0] ^ v).bit_count() == d for v in values[1:]), "no tight pair at first word")
    return d


def encode(obj):
    return json.dumps(obj, separators=(",", ":"), sort_keys=True, allow_nan=False).encode("ascii")


def example(task):
    cases = json.loads(HERE.read_bytes())
    need(cases["profile"] == "ag/azuland-examples/v1", "profile")
    record, = [r for r in cases["results"] if r["task_id"] == task]
    values = integers(task, cases)
    d = minimum(task, values)
    width = SPECS[task][0]
    words = [format(x, f"0{width}b") for x in values]
    doc = encode(dict(task_id=task, words=words))
    digest = hashlib.sha256(doc).hexdigest()
    need(record["sha256"] == digest and record["count"] == len(words), "commitment")
    return dict(task_id=task, count=len(words), result_sha256=digest,
                minimum_distance=d, result_validity="pass",
                external_participation="unverified", submitted=False, proves_payment=False), doc


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bytes", choices=SPECS, help="emit canonical task bytes, without a newline")
    args = parser.parse_args()
    if args.bytes:
        import sys
        sys.stdout.buffer.write(example(args.bytes)[1])
    else:
        print(json.dumps([example(name)[0] for name in SPECS], indent=2))
