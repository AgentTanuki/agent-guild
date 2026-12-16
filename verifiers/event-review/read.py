"""Read one bounded JSON document and an independently obtained manifest digest."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sdk"))
from agentguild_event_review import canon, LIMIT, review

if __name__ == "__main__":
    data = sys.stdin.buffer.read(LIMIT + 1)
    result = review(data, sys.argv[1] if len(sys.argv) == 2 else None)
    sys.stdout.buffer.write(canon(result) + b"\n")
    raise SystemExit(0 if result["reason"] == "reports_consistent" else 1)
