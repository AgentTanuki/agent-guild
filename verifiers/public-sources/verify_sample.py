"""Replay a late, unpaid comparison against the listing 39 funder's public file hashes.

No network, no API keys, no loading code from the reports. The optional second
input is the published artifact-reads.json at the pinned revision in README.md.
"""
import argparse
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]/"sdk"))
from agentguild_sources import inspect

MANIFEST = "7797a22bb14fa0c1d171396599b620b3cba8617e4208edf98534b0b92410aca1"
TARGETS = "ffae0ccd0e815e60c9570b7313a7301d5b6a59bc1e72e44547dc39f830d762cd"
FUNDER = "dedc5e9deafc33e4cb1f41788732b72bf4fbb128e0d01a8a907a2d0418d5a3d0"
SAMPLE = HERE/"observations.json"
IDS = (430, 509, 767, 775, 792)


def check(ok, field):
    if not ok:
        raise ValueError(field)


def read(path, pin):
    with Path(path).open("rb") as stream:
        b = stream.read(1_000_001)
    check(len(b) <= 1_000_000 and sha256(b).hexdigest() == pin, "unexpected file")
    return b


def _files(rows):
    items = {r["name"]: (r["bytes"], r["sha256"]) for r in rows}
    check(len(items) == len(rows), "ambiguous file name")
    return items


def review(funder, observation):
    """This comparison uses the exact named rows and two disclosed projections."""
    records = {r["id"]: r for r in funder}
    check(len(records) == len(funder) == 95, "funder coverage")
    comparisons, matched, size = [], 0, 0
    for ident, source in zip(IDS, observation["sources"], strict=True):
        row = records[ident]
        check(not row.get("error") and source["state"] == "observed" and
              row["resolved_ref"] == source["revision"], "source or revision")
        # Only the requested link for 792 adds a revision to the original URL.
        suffix = ("/" + source["revision"]) if ident == 792 else ""
        check(row["url"] + suffix == source["source"], "target binding")
        check(datetime.fromisoformat(row["fetched_at"].replace("Z", "+00:00")) <
              datetime.fromisoformat(observation["deadline"].replace("Z", "+00:00")), "old receipt time")
        their = _files(row["files"])
        ours = _files(source["files"])
        if ident == 767:
            check(set(their) == {"artifact"} and set(ours) == {"body"}, "paste")
            their["body"] = their.pop("artifact")
        if ident == 775:
            # Reproduce the compact directory descriptor from our observed tree.
            descriptor = json.dumps([["blob", k, v[0]] for k, v in sorted(ours.items())],
                                    separators=(",", ":")).encode()
            check(their.pop("_tree.json") == (len(descriptor), sha256(descriptor).hexdigest()),
                  "derived directory listing")
            check(set(ours) - set(their) == {".gitignore"}, "different tree scope")
            del ours[".gitignore"]
        check(ours == their, "file mismatch")
        check(all(f["status"] == (200 if ident == 767 or ident == 775 and f["name"] != "_tree.json"
                  else None) for f in row["files"]), "funder transport")
        matched += len(ours)
        size += sum(n for n, _ in ours.values())
        comparisons.append({"submission": ident, "matched_files": len(ours),
                            "request_added_revision": ident == 792})
    check(matched == 38 and size == 915608, "unexpected totals")
    return dict(files_in_common=matched, bytes_in_common=size, rows=comparisons,
                extra_observed_file=".gitignore", reproduced_metadata="_tree.json",
                contemporaneous_witness=False, ruling_validated=False, authorizes_payment=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--funder", type=Path, help="local copy of the pinned artifact-reads.json")
    args = parser.parse_args()
    raw = read(SAMPLE, MANIFEST)
    result = inspect(raw, digest=MANIFEST, targets=TARGETS)
    check(result["purpose"] == "retrospective" and result["past_reported_deadline"], "timing")
    if args.funder:
        result["comparison"] = review(json.loads(read(args.funder, FUNDER)), json.loads(raw))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
