"""Offline reader for exactly the frozen seven-case 402Mob experiment.

No network or wallet calls, no npm execution, no generic protocol verdict.
Usage: python verifiers/delivery/terms/replay.py PATH_TO_PUBLIC_EXPERIMENT
"""
from hashlib import sha256
import importlib.util
import json
from pathlib import Path
import re
import sys

from eth_account import Account
from eth_account.messages import encode_defunct

HERE = Path(__file__).resolve().parent
PLAN = "8a2a1c4c16e56a11d7abc8fbd7066e5ee9c6b7e72cc6e7a0e56b3e1549bceb0d"
spec = importlib.util.spec_from_file_location("age", HERE.parents[2] / "sdk/agentguild_freshness.py")
age = importlib.util.module_from_spec(spec)
spec.loader.exec_module(age)

ORIGIN = "https://transaction-evidence.fixture.invalid"
TOKEN = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def digest(raw):
    return sha256(raw).hexdigest()


def canonical(obj):
    # Sufficient for the ASCII keys, strings and small integers in this experiment.
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
                      allow_nan=False).encode()


def pinned(path, expected, size=None):
    require(path.is_file() and not path.is_symlink(), "regular file required")
    with path.open("rb") as f:
        raw = f.read(65537)
    require(len(raw) < 65537 and digest(raw) == expected, "digest mismatch")
    require(size is None or size == len(raw), "length mismatch")
    return raw


def load(folder):
    plan = json.loads(pinned(HERE / "plan.json", PLAN))
    sums = pinned(folder / "SHA256SUMS.txt", plan["sums_sha256"]).decode().splitlines()
    manifest = json.loads(pinned(folder / "manifest.json", plan["manifest_sha256"]))
    require(plan["manifest_sha256"] + "  manifest.json" in sums, "manifest missing")
    require(len(manifest["files"]) == 10 and len(manifest["cases"]) == 7, "wrong trial")
    require(not (folder / "fixtures").is_symlink(), "local fixtures required")
    files = {}
    for name, record in manifest["files"].items():
        require(re.fullmatch(r"fixtures/[a-z-]+\.(json|bin)", name), "fixture name")
        require(record["sha256"] + "  " + name in sums, "list mismatch")
        files[name] = pinned(folder / name, record["sha256"], record["bytes"])
    return plan, manifest, files


def compare(value, expected):
    if value is None or expected is None:
        return "absent"
    return "match" if value == expected else "mismatch"


def receipt(bundle, frozen):
    subject = bundle["subject"]
    item, = bundle["delivery"]["receipts"]
    message = item["message"]
    lines = message.split("\n")
    require(len(lines) == 9 and lines[:6] == [
        "402Mob delivery receipt authorization", "Origin: " + frozen["origin"],
        "Operation: " + frozen["id"], "Wallet: " + frozen["buyer"],
        "Result SHA-256: " + bundle["delivery"]["resultHash"], "Action: delivery:accepted"
    ], "wrong acknowledgment fields")
    require(re.fullmatch(r"Nonce: [a-f0-9]{64}", lines[6]) and
            lines[7] == "Expires: 2026-11-15T00:02:00.000Z" and
            lines[8] == ("This signature records the payer wallet's delivery acknowledgment. "
                         "It does not authorize a payment or certify work quality."), "receipt format")
    signer = Account.recover_message(encode_defunct(text=message), signature=item["signature"])
    require(signer == frozen["buyer"] == subject["buyer"], "wrong signer")
    # This is a historical synthetic acknowledgment. It contains no terms digest.


def bound(bundle, frozen, offered):
    unsigned = {k: v for k, v in bundle.items() if k != "bundleHash"}
    require(digest(canonical(unsigned)) == bundle["bundleHash"], "bundle hash")
    subject, offer = bundle["subject"], bundle["offer"]
    terms = offer["terms"]
    doc = terms["document"].encode()
    require(doc == offered and digest(doc) == terms["hash"], "terms bytes")
    details = json.loads(doc)
    require(details["schema"] == "402mob.offer-terms.v1" and
            bundle["protocol"] == "402mob.transaction-evidence.v2" and
            bundle["source"] == "unsigned_server_snapshot" and
            bundle["kind"] == frozen["kind"] == "operation" and
            bundle["origin"] == frozen["origin"] == ORIGIN and
            subject["operationId"] == frozen["id"] and subject["buyer"] == frozen["buyer"] and
            subject["seller"] == frozen["seller"] == details["payee"] and
            details["amountAtomic"] == subject["amountAtomic"] == "1000" and
            details["network"] == bundle["network"] == "eip155:8453" and
            details["asset"] == bundle["asset"] == TOKEN and
            details["contentType"] == bundle["delivery"]["contentType"] == "application/json",
            "operation binding")
    require(offer["merchantId"] == details["merchantId"] and offer["offerId"] == details["offerId"]
            and subject["route"] == f"/v1/merchants/{offer['merchantId']}/offers/{offer['offerId']}/checkout",
            "offer binding")
    receipt(bundle, frozen)
    return details


def examine(bundle, frozen, supplied, body, terms, reference):
    require({k: v for k, v in supplied.items() if k != "offerTermsHash"} ==
            {k: v for k, v in frozen.items() if k != "offerTermsHash"}, "unexpected expectations")
    details = bound(bundle, frozen, terms)
    spec = details["artifact"]
    require(spec["algorithm"] == "sha256-private-proof-v1", "artifact format")
    result = commitment = None
    if body is not None:
        require(len(body) <= spec["sizeUpperBound"], "artifact length")
        proof = bytes.fromhex(supplied["artifactProof"])
        require(len(proof) == 32, "proof size")
        result = digest(body)
        commitment = digest(b"402mob.artifact-commitment.v1\n" + proof + body)
    return dict(snapshot_hash="match", embedded_terms_hash="match", operation_fields="match",
                synthetic_receipt="signer_and_fields_match", receipt_binds_terms=False,
                result_bytes=compare(result, bundle["delivery"]["resultHash"]),
                commitment=compare(commitment, spec["commitment"]),
                supplied_terms=compare(digest(terms), supplied.get("offerTermsHash")),
                frozen_terms=compare(digest(terms), reference),
                capture_history_verified=False, settlement_event="unassessed", criterion="unassessed")


def controls(original, altered, files, frozen):
    body = files["fixtures/result-original.bin"]
    changed = files["fixtures/result-mutated.bin"]
    require(len(body) == len(changed) and sum(a != b for a, b in zip(body, changed)) == 1,
            "expected single mutation")
    for obj in (original, altered):
        terms = obj["offer"]["terms"]["document"].encode()
        copied = dict(frozen, offerTermsHash=obj["offer"]["terms"]["hash"])
        absent = examine(obj, frozen, copied, body, terms, None)
        require(absent["supplied_terms"] == "match" and absent["frozen_terms"] == "absent"
                and not absent["capture_history_verified"], "self-reference")
    a, b = (json.loads(x["offer"]["terms"]["document"]) for x in (original, altered))
    require(a["purchaseDecision"].pop("reuseTerms") != b["purchaseDecision"].pop("reuseTerms")
            and a == b and original["delivery"] == altered["delivery"], "substitution")
    return dict(mutated_bytes=1, altered_field="purchaseDecision.reuseTerms",
                same_delivery_section=True, self_reference_proves_capture=False,
                no_retained_pin="absent", evidence_01_equals_07=True)


def run(folder):
    plan, manifest, files = load(folder)
    def obj(name):
        return json.loads(files["fixtures/" + name + ".json"])

    reference = digest(files["fixtures/terms-original.json"])
    frozen = obj("expectations-frozen")
    require(reference == plan["reference_terms_sha256"] == frozen["offerTermsHash"] and
            digest(files["fixtures/expectations-frozen.json"]) == plan["reference_expectations_sha256"],
            "pin")
    original, altered = obj("bundle-original"), obj("bundle-substituted")
    documents = {digest(raw): raw for name, raw in files.items() if name.startswith("fixtures/terms-")}
    # The preflight reads the original public offer without consulting result data.
    rule = obj("task-criterion")
    require(rule["id"] == "freshness-at-fixed-time" and rule["maxAgeSeconds"] == 86400 and
            rule["referenceTime"] == "2026-11-15T00:00:00.000Z", "criterion")
    policy = dict(reference_time=rule["referenceTime"], max_age_seconds=rule["maxAgeSeconds"])
    declaration = obj("terms-original")["purchaseDecision"]["coverage"]["asOf"]
    preview = age.assess(source="declared_coverage", as_of=declaration, **policy)

    rows = []
    for case in manifest["cases"]:
        inputs = case["inputs"]
        bundle = json.loads(files[inputs["bundle"]])
        supplied = json.loads(files[inputs["expectations"]])
        name = inputs["resultBytes"]
        body = None if name is None else files[name]
        row = examine(bundle, frozen, supplied, body, documents[bundle["offer"]["terms"]["hash"]], reference)
        rows.append({"case": case["id"], **row})
    require(manifest["cases"][0]["inputs"] == manifest["cases"][6]["inputs"] and
            dict(rows[0], case=rows[-1]["case"]) == rows[-1], "evidence differs")
    checked = controls(original, altered, files, frozen)
    require(manifest["cases"][6]["externalCriterion"]["file"] == "fixtures/task-criterion.json",
            "criterion source")
    data = json.loads(files[manifest["cases"][6]["inputs"]["resultBytes"]])
    after = age.assess(source="result_as_of", as_of=data["asOf"], **policy)
    rows[-1]["criterion"] = {"within_limit": "pass", "too_old": "fail", "future": "fail"}.get(
        after["comparison"], "unassessed")
    predicted = [[row[k] for k in plan["columns"]] for row in rows] == plan["predictions"]
    return {"schema": "agent-guild/terms-comparison/v1", "synthetic": True,
            "manifest_sha256": plan["manifest_sha256"], "plan_sha256": PLAN,
            "ag_predictions_match": predicted, "cases": rows, "controls": checked,
            "buyer_rule_07": {**policy, "offer": preview, "result": after,
                              "same_date_in_fixture": declaration == data["asOf"]},
            "npm_verifier_executed": False, "independent_operator_verified": False,
            "spend_usdc": "0", "authorizes_payment": False, "authorizes_replay": False}


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Supply the local public experiment directory")
    print(json.dumps(run(Path(sys.argv[1])), sort_keys=True, indent=2))
