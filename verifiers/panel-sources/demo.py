"""Three artificial reviews of the same two-source rule. No network."""
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sdk"))
from agentguild_panel_sources import VERSION, assess


def batch(rows):
    return {"version": VERSION, "required": 2, "rows": [
        {"worker": i, "sources": sources} for i, sources in enumerate(rows, 1)
    ]}


def examples():
    cases = []
    for name, rows in [
        ("before", [[1, 1], [1], [2]]),
        ("ask_worker_three", [[1, 1], [1], [2, 3]]),
        ("ask_worker_one", [[1, 1, 3], [1], [2]]),
    ]:
        data = batch(rows)
        cases.append({"case": name, "input": data, "output": assess(json.dumps(data).encode())})
    return cases


if __name__ == "__main__":
    expected = json.loads(Path(__file__).with_name("cases.json").read_bytes())
    actual = examples()
    if actual != expected:
        raise SystemExit("held, unexpected example result")
    for case in actual:
        result = case["output"]
        print(case["case"], result["action"], result["minimum_after_one_source_loss"],
              result["one_new_source_options"])
