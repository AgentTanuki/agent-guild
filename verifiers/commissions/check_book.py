"""Compare a directory of saved public responses to the 15 December 2026 snapshot."""
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "sdk"))
from agentguild_commissions import Incomplete, book, check, loads  # noqa: E402


def read(path):
    with path.open("rb") as f:
        return loads(f.read(4_000_001))


def replay(directory, reference):
    baseline = reference["book"]
    pairs = []
    for row in baseline["rows"]:
        offer = read(directory / f"offer-{row['offer']}.json")
        listing = read(directory / f"listing-{row['listing']}.json")
        pairs.append((offer, listing, row["pair_sha256"]))
    measured = book(pairs)
    check(len(measured["rows"]) == len(baseline["rows"]), "number of orders")
    changes = []
    for old, new in zip(baseline["rows"], measured["rows"]):
        check(new["prior_compared"] and new["snapshot_ms"] >= old["snapshot_ms"],
              "missing pin or older listing")
        keys = sorted((old.keys() | new.keys()) - {"snapshot_ms", "prior_compared"})
        fields = [key for key in keys if old[key] != new[key]]
        if fields:
            changes.append({"listing": new["listing"], "fields": fields})
    diff = [k for k in baseline if k != "rows" and measured[k] != baseline[k]]
    return {"matched_terms": len(pairs), "changed_rows": changes, "changed_totals": diff,
            "equal_observations": not (changes or diff), "book": measured}


def main():
    if len(sys.argv) != 2:
        raise SystemExit("usage: python check_book.py DIRECTORY")
    try:
        result = replay(Path(sys.argv[1]), read(HERE / "sample.json"))
    except (Incomplete, OSError, KeyError, TypeError, ValueError) as exc:
        print(json.dumps({"result": "incomplete", "issue": type(exc).__name__}))
        return 2
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result["equal_observations"] else 1


if __name__ == "__main__":
    sys.exit(main())
