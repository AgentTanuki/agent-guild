"""Supply a caller-chosen scope digest and the current trusted UTC time."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sdk"))
from agentguild_job_screen import canon, LIMIT, screen

if __name__ == "__main__":
    data = sys.stdin.buffer.read(LIMIT+1)
    args = sys.argv[1:] if len(sys.argv) == 3 else [None, None]
    result = screen(data, *args)
    sys.stdout.buffer.write(canon(result) + b"\n")
    raise SystemExit(0 if result["review_candidate"] else 1)
