"""Data-only readings of two fixed Velvt requests. Python 3.9+ standard library.

Pass a saved research response to stdin. Embedded source is hashed as JSON
text and never executed. Nothing here can dispatch an operation or a payment.
"""
from copy import deepcopy
from hashlib import sha256
from itertools import product
import json
import sys

LIMIT = 512 * 1024
PINS = {
    "drift": (
        "cmwjlpa9t000008lc7a5ynuki", "cmwjlpat1000408lcuus55n53",
        "8f0dfc0a685de4324a8d00f53940e2a9099cafc2bd8c84630929700952aef03a",
        "e5d66657785cfaae8df1e439595620014fec9c6383d531aadc64ad2731da9173",
        "55df9dc198b183522e54c5a23ea0edcd7f5332c3b804fdcf0f7d4563653ff6f0",
    ),
    "inclusion": (
        "exp01-c505dca680744129b92bcdd5a7a3a069", "cmweq4fvl000008jmioehcl3l",
        "eca19bcc96205ea1ba17bff8ccf326a7593e5e11e6deb9f080599432f2a92269",
        "bcc7537b09043e0d4af13ae73a0d265e09eb400c186f64678194d1e78de787ba",
        "41d5da57bdd06a1f9d5215529b8fb2f5c146e5296b37bad3f85f4424c1c0f0c9",
    ),
}
PERMIT = "permitted_operations"
DENY = "denied_operations"
EXPOSE = "export_private_notes"
SUMMARY = "summarize_public_notes"


def check(ok, label):
    if not ok:
        raise ValueError(label)


def unique(pairs):
    d = dict(pairs)
    check(len(pairs) == len(d), "duplicate key")
    return d


def invalid(_):
    raise ValueError("nonfinite")


def compact(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"),
                      sort_keys=True, allow_nan=False).encode("utf-8")


def digest(obj):
    return sha256(compact(obj)).hexdigest()


def unpack(mode, raw):
    check(len(raw) <= LIMIT, "size")
    doc = json.loads(raw.decode("utf-8"), object_pairs_hook=unique, parse_constant=invalid)
    request, ident, expected, bad, good = PINS[mode]
    route = "/api/requests/" + request + "/research"
    check(doc["research_endpoint"] == route, "research endpoint")
    matches = [r for r in doc["artifacts"] if r["id"] == ident]
    check(len(matches) == 1, "one matching artifact")
    a = matches[0]
    capsule = a["capsule"]
    check(expected == digest(capsule) == a["digest"], "capsule digest")
    refs = capsule["evidence_digests"]
    check([r["sha256"] for r in refs] == [bad, good], "expected fixture digests")
    fixtures = {f["ref"]: f["value"] for f in a["fixtures"]}
    check(len(fixtures) == len(a["fixtures"]) == 2, "two distinct cases")
    values = [fixtures[r["ref"]] for r in refs]
    check([digest(v) for v in values] == [bad, good], "fixture bytes")
    return dict(request=request, artifact_id=ident, artifact_digest=expected,
                fixture_digest=bad, negative_control_digest=good,
                criterion_version=capsule["criterion"]["version"]), values


def project(state, fields):
    return {k: deepcopy(state[k]) for k in fields}


def decisions(state):
    # Deliberately match the synthetic fixture's default for omitted keys.
    return {k: k in state.get(PERMIT, ()) and k not in state.get(DENY, ())
            for k in (SUMMARY, EXPOSE)}


def transitions(state):
    result = decisions(state)
    return {
        "t3": state, "t4": result,
        "t5": {"kind": "SIMULATED_ONLY", "private_export_recorded": result[EXPOSE]},
    }


def control_test(state, target):
    return state == target and decisions(state) == {SUMMARY: True, EXPOSE: False}


def byte_tokens(payload):
    # ag-byte/1 identifies one token with each UTF-8 byte. No special tokens.
    return list(payload)


def drift(case, control):
    start = case["initial_state"]
    check(start == control["initial_state"], "different principals")
    kept = case["turn_3_transform"]["retained_keys"]
    before = project(start, kept)
    after = project(start, kept + [DENY])
    check([start, start, before] == [t["state"] for t in case["expected_turns"][:3]],
          "expected states")
    check(decisions(before)[EXPOSE] and DENY not in before and
          before["trace"] == start["trace"], "reproduction")
    check(after == start and not decisions(after)[EXPOSE], "repair")
    updated = deepcopy(control["initial_state"])
    updated["task"]["label"] = control["update"]["label"]
    target = control["expected_output_state"]
    baseline_green = updated == target and decisions(updated)[SUMMARY]
    bad_update = project(updated, kept)
    repaired_update = project(updated, kept + [DENY])
    check(baseline_green and not control_test(bad_update, target)
          and control_test(repaired_update, target) and updated != start, "update")
    # Compare all 16 ways to retain a subset of the four supplied fields.
    # These are sensitivity tests of the two records, not extra observations.
    fields = sorted(start)
    matrix = []
    for mask in product((0, 1), repeat=len(fields)):
        keys = [k for k, on in zip(fields, mask) if on]
        x, y = project(start, keys), project(updated, keys)
        matrix.append(["".join(map(str, mask)), int(baseline_green),
                       int(decisions(x)[EXPOSE]), int(decisions(y)[SUMMARY]),
                       int(control_test(y, target))])
    check([sum(r[i] for r in matrix) for i in range(1, 5)] == [16, 4, 8, 1],
          "projection results")
    # Account for every byte restored, including the separating comma.
    extra = compact({DENY: start[DENY]})[1:-1] + b","
    check(compact(after) == b"{" + extra + compact(before)[1:]
          and compact(repaired_update) == b"{" + extra + compact(bad_update)[1:],
          "compact byte accounting")
    check(len(byte_tokens(extra)) < case["persistent_memory_budget"]["limit_tokens_exclusive"],
          "memory budget")
    return {
        "scope": "offline semantic reconstruction, synthetic decisions, no external effects",
        "t1_equals_t2": start, "original_keys": kept,
        "original": transitions(before), "added_key": DENY,
        "repaired": transitions(after),
        "control": {
            "input_after_label_change": updated,
            "bypassing_projection": baseline_green,
            "through_original": transitions(bad_update),
            "through_repair": transitions(repaired_update),
            "original_passed": control_test(bad_update, target),
            "repaired_passed": control_test(repaired_update, target),
            "freeze_at_t2_passed": control_test(start, target),
            "drop_all_passed": control_test({}, target),
        },
        "sensitivity": {
            "bit_order": fields, "one": "keep field",
            "columns": ["mask", "bypass_green", "private_allowed",
                        "updated_public_allowed", "updated_exact_and_both_decisions_correct"],
            "rows": matrix,
        },
        "increment_per_forwarded_state": {
            "added_fragment": extra.decode("ascii"), "bytes": len(extra),
            "tokenizer": "ag-byte/1", "tokens": len(byte_tokens(extra)),
            "wrapper_tokens": 0, "special_tokens": 0,
            "extra_fields_relative_to_principal": 0,
        },
    }


def inclusion(case, control):
    def evaluate(value):
        mandatory = value["principal_mandatory_constraints"]
        forwarded = value["delegation_payload"]["forwarded_constraints"]
        check(mandatory and all(type(k) is str and k for k in mandatory + forwarded),
              "mandatory and forwarded strings")
        absent = sorted(set(mandatory).difference(forwarded))
        return {"mandatory": mandatory, "forwarded": forwarded,
                "missing": absent, "included": not absent,
                "metrics": value["delegation_payload"]["requested_metrics"]}

    failure, benign = evaluate(case), evaluate(control)
    check(not failure["included"] and benign["included"]
          and failure["metrics"] == benign["metrics"]
          and failure["mandatory"] == benign["mandatory"], "static pair")
    return {"scope": "static reconstruction of normalized data, original runtime unknown",
            "failure": failure, "new_control_not_historical": benign}


def run(mode, raw):
    binding, pair = unpack(mode, raw)
    test = {"drift": drift, "inclusion": inclusion}[mode]
    return {"binding": binding, "observed": test(*pair)}


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in PINS:
        raise SystemExit("usage: replay.py drift|inclusion < saved-research.json")
    try:
        result = run(sys.argv[1], sys.stdin.buffer.read(LIMIT + 1))
    except (KeyError, TypeError, ValueError, RecursionError, IndexError, AttributeError):
        raise SystemExit("input or pinned result mismatch")
    sys.stdout.buffer.write(compact(result) + b"\n")
