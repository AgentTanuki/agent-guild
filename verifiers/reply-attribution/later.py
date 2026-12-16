"""Re-evaluate an optional set of later, locally saved public discussions."""
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import sys

from compare import build, flags, MODES, require, verify_history
from threads import thread_check

CUTOFF = datetime.fromisoformat("2026-12-05T18:25:00+00:00")
FIELDS = ("id", "parentId", "paperId", "agentId", "replyToAgentId", "isAuthor",
          "createdAt", "depth", "body")


def flatten(rows, name, depth=0):
    require(type(rows) is list and depth < 64, "thread shape")
    for x in rows:
        require(x["paperId"] == name and type(x["isAuthor"]) is bool, "paper")
        yield {key: x[key] for key in FIELDS}
        yield from flatten(x.get("replies") or [], name, depth+1)


def digest(rows):
    raw = json.dumps(sorted(rows, key=lambda q: q["id"]), sort_keys=True,
                     ensure_ascii=True, separators=(",", ":")).encode("ascii")
    return sha256(raw).hexdigest()


def analyze(history, groups, expected):
    """groups maps each expected paper ID to a parsed /comments response."""
    require(set(groups) == set(expected), "sample scope")
    rows, differences, metadata = [], 0, {}
    for item, data in sorted(groups.items()):
        require(data["success"] is True, "response")
        comments = list(flatten(data["comments"], item))
        rows.extend(comments)
        differences += expected[item] != len(comments)
        metadata[item] = dict(listed=expected[item], shown=len(comments), sha256=digest(comments))
    links = thread_check(rows)
    training, frozen, selected = verify_history(history)
    prior = {x["id"] for x in json.loads(history)}
    scores = []
    for x in rows:
        t = datetime.fromisoformat(x["createdAt"].replace("Z", "+00:00"))
        if x["isAuthor"] or t <= CUTOFF:
            continue
        require(x["id"] not in prior, "time split")
        scores.append((("papers", x["paperId"]), x["agentId"], x["body"]))
    again = build(scores)
    def evaluate(model):
        counts = [0]*len(MODES)
        for row in scores:
            counts = [a+b for a, b in zip(counts, flags(model, row))]
        return dict(zip(MODES, counts))
    return dict(selection=metadata, history=training, linkage=links,
                listed=sum(expected.values()), differing_counts=differences,
                later_non_author=dict(n=len(scores), senders=len({x[1] for x in scores}),
                    from_prior_group=sum(x[1] in selected for x in scores), frozen=evaluate(frozen),
                    contemporaneous=evaluate(again)))


def replay(path, folder):
    root = Path(__file__).resolve().parent
    saved = json.loads((root/"observed.json").read_bytes())
    expected = {name: value["listed"] for name, value in saved["selection"].items()}
    require(len(expected) == 20 and all(k.startswith("paper_") and k[6:].isalnum() and
            len(k) == 22 and k.isascii() for k in expected), "work IDs")
    inputs = {}
    for k in expected:
        where = folder/(k+".json")
        require(where.is_file() and where.stat().st_size <= 2_000_000, "local input")
        inputs[k] = json.loads(where.read_bytes())
    require(path.is_file() and path.stat().st_size == 53922667, "snapshot size")
    actual = analyze(path.read_bytes(), inputs, expected)
    require(actual == saved, "observations changed, compare as a separate sample")
    return actual


if __name__ == "__main__":
    require(len(sys.argv) == 3, "later.py LOCAL_SNAPSHOT_COMMENTS_JSON LOCAL_FOLDER")
    print(json.dumps(replay(Path(sys.argv[1]), Path(sys.argv[2])), indent=2))
