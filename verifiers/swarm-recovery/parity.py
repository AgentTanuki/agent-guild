"""Optional comparison with the referenced AG checkout. No network or store."""
from copy import deepcopy
from hashlib import sha256
import inspect
from itertools import product
import json
from pathlib import Path
from random import Random
import sys

import review

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "live/guild/app/recovery.py"
PIN = "5080b96bcfdc854b62972b26aca377c4ec1a3359f52204cae5b4ea0fb5e07332"


def check(ok):
    if not ok:
        raise RuntimeError("parity check failed")


def get_core():
    check(sha256(SOURCE.read_bytes()).hexdigest() == PIN)
    sys.path.insert(0, str(ROOT / "live/guild"))
    from app import recovery
    check(Path(recovery.__file__).resolve() == SOURCE)
    check(inspect.getsource(review._decide) == inspect.getsource(recovery._decide))
    check(review.REFUND_CHECK == recovery.REFUND_CHECK)
    schema = recovery.Attempt.model_json_schema()
    check(set(schema["required"]) == review.REQUIRED)
    check(set(schema["properties"]) == review.ALLOWED)
    for field, values in review.CHOICES.items():
        check(schema["properties"][field]["enum"] == list(values))
    return recovery


def compare(core, attempts, rand):
    # Give each worker a separate arbitrary numbering. Do not use
    # translate() to compute the expected answer.
    expected = core.reconcile([core.Attempt(**row) for row in attempts])
    split = []
    i = 0
    while i < len(attempts):
        n = rand.randint(1, len(attempts) - i)
        part = deepcopy(attempts[i:i+n])
        links = {}
        for c in review.COLUMNS:
            values = sorted({x[c] for x in part if x.get(c) is not None})
            local = dict(zip(values, rand.sample(range(1, 33), len(values))))
            for row in part:
                if row.get(c) is not None:
                    row[c] = local[row[c]]
            links[c] = {str(j): v for v, j in local.items()}
        split.append(dict(slot=len(split)+1, links=links, attempts=part))
        i += n
    rand.shuffle(split)
    raw = json.dumps(dict(schema=review.INPUT, expected_batches=len(split), batches=split),
                     separators=(",", ":")).encode()
    actual = review.review(raw, sha256(raw).hexdigest())
    check(actual["status"] == "review_locally" and actual["payment_hold"])
    check(not actual["authorized_actions"] and not actual["authorizes_payment"]
          and not actual["authorizes_replay"] and not actual["authorizes_status_read"])
    for d in actual["decisions"]:
        d.pop("reused_columns", None)
    check(sorted(expected["decisions"], key=lambda x: x["purchase"]) == actual["decisions"])
    return {d["action"] for d in actual["decisions"]}, len(split)


def main():
    core = get_core()
    rand = Random(8633)
    actions = set()
    single, multi, divided = 0, 0, 0
    flags = (False, True)
    for state in product(*review.CHOICES.values(), flags, flags, flags, flags):
        # Every choice and flag combination, with and without a transfer.
        row = dict(zip(review.CHOICES, state[:5]))
        row.update(purchase=1, terms=1, authorization=1, delivered=state[5],
                   original_retained=state[6], seller_replay_verified=state[7],
                   transfer=1 if state[8] else None)
        choices, _ = compare(core, [row], rand)
        actions.update(choices)
        single += 1
    for _ in range(1500):
        n = rand.randint(2, 32)
        rows = []
        for i in range(n):
            row = {k: rand.choice(v) for k, v in review.CHOICES.items()}
            row.update({k: rand.randint(1, rand.choice([3, 8, 32])) for k in review.COLUMNS})
            row.update({k: rand.choice(flags) for k in sorted(review.FLAGS)})
            if row["settlement"] != "confirmed" and rand.randrange(10):
                del row["transfer"]
            rows.append(row)
        choices, batches = compare(core, rows, rand)
        actions.update(choices)
        multi += 1
        divided += int(batches > 1)
    check(single == 69120 and multi == 1500 and divided > 1200)
    print(json.dumps(dict(server=PIN, single=single, multi=multi, divided=divided,
                          actions=sorted(actions), mismatches=0), sort_keys=True))


if __name__ == "__main__":
    main()
