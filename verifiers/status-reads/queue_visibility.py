"""Compare the reviewer's saved bytes to an observer it never queries.

Only a fictional, offline experiment. The expected results are in coverage-plan.json.
The two pages in reader/ are derived from the observations.
"""
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
PAGES = HERE / "reader"
PLAN = "f1753e93abae37b56f837f98d44eee9866510f434683ec044427f2930c355a58"
DENIED = ("authorizes_read", "authorizes_payment", "authorizes_replay",
          "delivery_proven", "budget_reserved")
# Opaque page labels. The reviewer receives only the visible edit.
EXAMPLES = {
    "D4": ("no_reference", False, None, "expected_missing"),
    "H6": ("visible_queue_append", True, 3, "expected_visible"),
    "M2": ("same_queue", False, 2, "expected_control"),
    "T9": ("unseen_queue_append", False, 3, "expected_failure"),
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def wire(value):
    return json.dumps(value, separators=(",", ":"), sort_keys=True, allow_nan=False).encode("ascii")


def digest(data):
    return sha256(data).hexdigest()


def observe(added):
    """One isolated review. No reference, source name or case identifier as input."""
    from unittest.mock import patch
    from consume import change, example, gate, plan, start
    scenario, states = example()
    with TemporaryDirectory() as folder:
        path = Path(folder) / "review.sqlite"
        identity, challenge = start(path, scenario)
        store = gate.BillingReview(path, identity)
        with patch.object(gate, "_now", return_value=scenario["now"]):
            if added:
                change(store, scenario, states, "queued")
            result = store.consume(config=plan(scenario), challenge=challenge,
                                   checkpoint=scenario["checkpoint"])
        actual = gate.BillingReview(path, identity).inspect()
        require(wire(result) == wire(actual["history"]), "history did not survive")
        return wire(actual)


def invoke(added):
    require(type(added) is bool, "edit")
    answer = subprocess.run(
        [sys.executable, "-B", str(Path(__file__).resolve()), "--edit" if added else "--base"],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, timeout=20, check=True,
    ).stdout
    require(wire(json.loads(answer)) == answer, "noncanonical output")
    return answer


def reference(count):
    """Build a separate observer from the public generation rules, without the review SDK."""
    if count is None:
        return None
    require(type(count) is int and count in (2, 3), "fixture count")
    return wire(dict(basis=digest(b"base contract"), generation=5+count, deferred=[
        dict(id=digest(f"op {n}".encode()), revision=digest(f"terms {n}".encode()))
        for n in range(1, count+1)
    ]))


def revision(state):
    data = json.loads(state)
    pairs = sorted([op["id"], op["revision"]] for op in data["deferred"])
    return digest(b"agent-guild/billing-revision/1\n" + wire(dict(data, deferred=pairs)))


def compare(raw, outside):
    """Evaluate the fixed experiment after freezing the raw history. No network or authority."""
    value = json.loads(raw)
    history = value["history"]
    require(wire(value) == raw and history["recorded"] is True, "incomplete review")
    for record in (value, history):
        require(all(record[field] is False for field in DENIED), "permission")
    require(history["revision_sha256"] == value["revision"] and
            history["workers_sha256"] == value["roster"], "changed after review")
    checkpoint = revision(reference(2))
    local = history["verdict"]
    require(local in ("consistent_at_check", "hold"), "verdict")
    ok = local == "consistent_at_check"
    if outside is None:
        status, coverage = "missing", "unknown"
    else:
        require(outside in (reference(2), reference(3)), "unexpected reference fixture")
        status = "same" if revision(outside) == checkpoint else "changed"
        if status == "same":
            coverage = "agrees_on_fixture" if ok else "unexpected_hold"
        elif ok:
            coverage = "missed_change"
        elif value["revision"] == revision(outside):
            coverage = "caught_change"
        else:
            coverage = "hold_unexplained"
    return f"local={local} reference={status} coverage={coverage} permissions=none"


def experiment(reader=invoke):
    raw_plan = (HERE / "coverage-plan.json").read_bytes()
    require(digest(raw_plan) == PLAN, "plan changed")
    plan = json.loads(raw_plan)
    # The references remain in the parent. The child reads the public synthetic
    # checkpoint in a new interpreter and has no indication which card it is.
    outside = {k: reference(v[2]) for k, v in EXAMPLES.items()}
    raw = {k: reader(v[1]) for k, v in EXAMPLES.items()}
    require(raw["M2"] == raw["T9"] == raw["D4"] != raw["H6"], "indistinguishability")
    lines = []
    local = {}
    later = {}
    for label, (name, edit, _, goal) in EXAMPLES.items():
        obj = json.loads(raw[label])
        seen = reference(3 if edit else 2)
        require(obj["revision"] == revision(seen) and obj["generation"] == json.loads(seen)["generation"],
                "visible revision")
        line = name + " " + compare(raw[label], outside[label])
        require(line == plan[goal], "result differs from plan for " + name)
        lines.append(line)
        local[label] = dict(saved_review_sha256=digest(raw[label]), local_verdict=obj["history"]["verdict"],
                            observed=json.loads(seen))
        later[label] = None if outside[label] is None else json.loads(outside[label])
    return lines, local, later


def sheets(local, later):
    one = dict(
        page=1, fictional=True,
        question="The four cards are separate trials with the same starting work and signed checkpoint. Record which local reviews match and whether the full queue is known from this page. Give your reading before fetching page two.",
        scope="The reviewer compares the observed queue with the checkpoint. A match is consistent_at_check. A difference gives hold. No outcome grants a read, retry or payment.",
        checkpoint=json.loads(reference(2)), cards=local,
    )
    two = dict(
        page=2, fictional=True,
        question="Here is a separate queue inventory at the same instant for each trial where available. Assume each supplied inventory is complete for that trial. Null means unavailable. Compare against the original checkpoint. Which local decision missed a change, which caught it, which agreed, and which lacks evidence? Name a distinguishing field.",
        rule="Queue equality requires the same basis, generation and set of (id, revision) pairs. Row order is immaterial. A new generation matters even if the set returns to its old contents.",
        inventories=later,
    )
    return {f"page-{page['page']}.json": (json.dumps(page, indent=2) + "\n").encode()
            for page in (one, two)}


def verify(pages, root=PAGES):
    for name, payload in pages.items():
        require((root / name).read_bytes() == payload, "fixture changed " + name)


if __name__ == "__main__":
    args = sys.argv[1:]
    if args in (["--base"], ["--edit"]):
        sys.stdout.buffer.write(observe(args == ["--edit"]))
    else:
        require(args in ([], ["--json"]), "usage")
        lines, first, second = experiment()
        verify(sheets(first, second))
        if args:
            print(json.dumps(dict(lines=lines, authorized_actions=[])))
        else:
            print(*lines, sep="\n")
