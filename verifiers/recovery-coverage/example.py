"""Three invented workers. No real credentials or provider calls."""
from copy import deepcopy
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "sdk"))
from agentguild_recovery_coverage import assess


def fixture():
    return json.loads((HERE / "split.json").read_text())


def roster(modes):
    """Use 0 for neither, 1 for status, 2 for result and 3 for both."""
    base = fixture()
    people = base["workers"]
    base["workers"] = [dict(worker=i, available=True,
                            status=dict(people[0]["status"], worker=i) if mode & 1 else None,
                            result=dict(people[1]["result"], worker=i) if mode & 2 else None)
                       for i, mode in enumerate(modes, start=1)]
    return base


def cases():
    paired = roster([3, 3, 0])
    late = deepcopy(paired)
    late["workers"][1]["result"]["expires"] = 122
    interrupted = deepcopy(late)
    interrupted["workers"][0]["available"] = False
    return dict(split=fixture(), both=paired, expiry=late, worker_lost=interrupted)


if __name__ == "__main__":
    print(json.dumps({k: assess(x) for k, x in cases().items()}, indent=2))
