"""Exhaustive coverage test. These are constructed cases, not likelihoods."""
from collections import Counter
from itertools import product
import json

from example import assess, roster


def check(condition):
    if not condition:
        raise ValueError("Unexpected recovery coverage")


def sweep():
    # Give every worker its own local, synthetic binding for each stage.
    choices = [roster([i] * 8) for i in range(4)]
    masks = {k: [i + 1 for i in range(8) if k & (1 << i)] for k in range(256)}
    sample = choices[0]
    counts = Counter()
    without = 0
    for status, result in product(masks, repeat=2):
        people = [choices[((status >> i) & 1) + 2 * ((result >> i) & 1)]["workers"][i]
                  for i in range(8)]
        d = dict(sample, workers=people)
        report = assess(d)
        same = status & result
        check(report["status_workers"] == masks[status])
        check(report["result_workers"] == masks[result])
        check(report["complete_workers"] == masks[same])
        check(report == assess(dict(d, workers=people[::-1])))
        check(not any(value for name, value in report.items() if name.startswith("authorizes_")))
        counts[report["state"]] += 1
        counts["cases"] += 1
        counts["team_has_both"] += bool(status and result)
        counts["one_worker_has_both"] += bool(same)
        counts["split_overcount"] += bool(status and result and not same)
        survives = True
        for i in range(8):
            # Drop one worker rather than simulating a new account or grant.
            subset = people[:i] + people[i + 1:]
            sub = assess(dict(d, workers=subset))
            expected = same & ~(1 << i)
            check(sub["complete_workers"] == masks[expected])
            survives &= bool(expected)
            without += 1
        check(survives == report["survives_one_worker_loss"])
        counts["robust_to_one_loss"] += survives
    check(counts["single_worker"] == 8 * 3**7)
    check(counts["multiple_workers"] == 4**8 - 3**8 - 8 * 3**7)
    check(counts["split_access"] == 3**8 - 2 * 2**8 + 1)
    check(counts["incomplete"] == 2 * 2**8 - 1)
    return dict(counts, removals=without)


if __name__ == "__main__":
    print(json.dumps(sweep(), sort_keys=True))
