"""Read one bounded local evidence bundle and a separately retained scope digest."""
from pathlib import Path
import json
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sdk"))
from agentguild_bounty_review import MAX_BYTES, review


if __name__ == "__main__":
    args = sys.argv[1:]
    saved = args[:1] == ["--saved"]
    if saved:
        args = args[1:]
    result = review(sys.stdin.buffer.read(MAX_BYTES + 1), args[0] if len(args) == 1 else None, saved=saved)
    print(json.dumps(result, sort_keys=True))
    raise SystemExit(0 if result["outcome"] == "selection_observed" else 2)
