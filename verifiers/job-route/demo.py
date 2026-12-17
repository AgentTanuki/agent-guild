"""Use only the packaged fictional example."""
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "sdk"))
from agentguild_job_route import parse, screen

if __name__ == "__main__":
    job = parse((HERE / "example.json").read_bytes())
    print(json.dumps(screen(job, now=2000000001, max_age=60), sort_keys=True))
