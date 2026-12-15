"""Run both receipt worlds on the same synthetic CSV."""
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sdk"))
from agentguild_payout_positions import compare

HEADER = "order,tx,index_kind,i,status,atomic\n"
X = "R,p,block,2,ok,500"
Y = "R,p,receipt,1,ok,500"
EXPORT = HEADER + X + "\n" + Y + "\n"
SCOPE = dict(chain="example", asset="demo", unit="cent")


def example(two=False):
    logs = ([dict(block_index=0, unrelated=True),
             dict(block_index=1, order="R", atomic=500)] if two else
            [dict(block_index=1, unrelated=True)])
    logs.append(dict(block_index=2, order="R", atomic=500))
    receipt = dict(**SCOPE, tx="p", block="X", final=True, complete=True, success=True, logs=logs)
    return dict(**SCOPE, due={"R":1000}, receipts=[receipt])


def run():
    first = compare(example(), EXPORT)
    second = compare(example(True), EXPORT)
    unknown = compare(example(), EXPORT.replace("receipt", "?"))
    missing = compare(None, EXPORT)
    if not (first["events"] == 1 and first["orders"][0]["gap"] == -500 and
            second["events"] == 2 and second["orders"][0]["gap"] == 0 and
            unknown["state"] == missing["state"] == "hold"):
        raise ValueError("control failed")
    return dict(rows=EXPORT, one=first, two=second, unknown=unknown, missing=missing)


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
