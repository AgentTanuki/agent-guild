"""Two fictional cards at the same decision instant. Nothing is fetched."""
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "sdk"))
from agentguild_prepaid import compare_status_price

WINDOW = dict(now=1800000054, clock_error=1, read_budget=4, session_until=1800000060,
              trusted_until=1800000120, meter="unchanged")


def examples():
    zero, unknown = (HERE / "fee-cards.jsonl").read_bytes().splitlines()
    return {label: compare_status_price(raw, **(WINDOW | patch))
            for label, raw, patch in [
                ("zero", zero, {}),
                ("explicit_unknown", unknown, {}),
                ("missing_fee", b'{"status_idempotent":true}', {}),
                ("last_second", zero, {"now": 1800000055}),
                ("changed_balance", zero, {"meter": "changed"}),
                ("unobserved_balance", zero, {"meter": "unknown"}),
            ]}


if __name__ == "__main__":
    print(json.dumps(examples(), indent=2))
