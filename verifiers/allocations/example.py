"""Fictional examples only. No user input or external libraries."""
import importlib.util
from pathlib import Path
import json

path = Path(__file__).resolve().parents[2] / "sdk" / "agentguild_allocations.py"
spec = importlib.util.spec_from_file_location("allocations", path)
api = importlib.util.module_from_spec(spec)
spec.loader.exec_module(api)

PLAN = b"scope,job,role,recipient,units\n1,1,1,1,4\n1,2,1,1,6\n"
TRANSFER = b"scope,receipt,position,recipient,units\n1,3,0,1,10\n"
ORIGINAL = b"scope,receipt,position,job,role,units\n1,3,0,1,1,4\n1,3,0,2,1,6\n"
# Saved values for this example. A caller must authenticate its own originals.
PLAN_PIN = "129282f6784bcc22d9d43dc129c2f82e18c96297bd88c29658058f2c1e06c4ca"
CONTEXT = "4026dcc20e592534746c456b4df470c354d64bcdf8f7147cf34d2510053a616e"
RECORD_PIN = "ab673e738f77ab09128ca7a5993af49c39067b0d6d73b35162c6efc1bae5ed85"


def examples():
    def check(record):
        return api.compare(PLAN, TRANSFER, PLAN_PIN, allocation=record,
                           context_sha256=CONTEXT, protected_record_sha256=RECORD_PIN)
    return {
        "missing": api.compare(PLAN, TRANSFER, PLAN_PIN),
        "retained": check(ORIGINAL),
        "changed": check(ORIGINAL.replace(b",4\n", b",5\n").replace(b",6\n", b",5\n")),
    }


if __name__ == "__main__":
    print(json.dumps(examples(), sort_keys=True, indent=2))
