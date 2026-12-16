"""Try a missing listing with the fictional observation. No external calls."""
import json
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sdk"))
import agentguild_award_recovery as tool


def encode(x):
    return json.dumps(x, separators=(",", ":"), sort_keys=True).encode()


def sample():
    return json.loads(Path(__file__).with_name("sample.json").read_bytes())


def run():
    x = sample()
    expected, obs = x["award"], x["observation"]
    # Same invented record on both sides for the demo only.
    args = (encode(expected), encode(obs), encode(obs))
    wrong = tool.compare(encode(dict(expected, worker=x["other_equal_worker"])), *args[1:])
    db = sqlite3.connect(":memory:")
    try:
        unlisted = tool.record(db, *args)
        listed = tool.record(db, *args, listing_signature=obs["signature"])
        stale = tool.record(db, *args)
    finally:
        db.close()
    if not (wrong["state"] == "hold" and unlisted["state"] == "observed" and
            unlisted["new_observations"] == 1 and listed["new_observations"] == 0
            and stale["new_observations"] == 0 and stale["ever_matched_listing"]):
        raise ValueError("unexpected control")
    return dict(same_amount_other_worker=wrong["reason"],
                gross_usdc_base_units=unlisted["facts"]["gross_usdc"],
                new_observations=[r["new_observations"] for r in (unlisted, listed, stale)],
                listing_evidence_preserved=stale["ever_matched_listing"],
                authorizes_retry=stale["authorizes_retry"])


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
