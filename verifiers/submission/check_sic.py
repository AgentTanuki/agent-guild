"""Offline fictional input. No account, chain request or submission."""
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "sdk"))
from agentguild_sic import screen


def wire(data):
    return json.dumps(data, separators=(",", ":")).encode()


def example():
    data = json.loads((HERE / "sic.json").read_bytes())
    return screen(wire(data["first"]), wire(data["second"]), **data["offer"])


if __name__ == "__main__":
    print(json.dumps(example(), indent=2))
