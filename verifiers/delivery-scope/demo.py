"""No downloads. Reconstruct the public, fictional trajectory exercise."""
from hashlib import sha256
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from sdk import agentguild_delivery_scope as check


def wire(doc):
    return json.dumps(doc, sort_keys=True, separators=(",", ":")).encode("ascii")


def payload(i, source=None):
    move = i if source is None else source
    return "".join(f"{i},{f},{(17 * move + f) % 101}\n" for f in range(64)).encode("ascii")


def files():
    return [(str(i), payload(i)) for i in range(64)]


def manifest(parts, **changes):
    fixed = dict(schema=check.CONTRACT, issuer="synthetic-lab", offer="motion-A",
                 revision="rev-1", order="sample-request-17",
                 preview_sha256=sha256(payload(0)).hexdigest(),
                 items=[[label, sha256(data).hexdigest()] for label, data in parts])
    return wire({**fixed, **changes})


def toy():
    parts = files()
    original = manifest(parts)
    saved = check.pin(original)
    preview_file = payload(0)

    def run(delivery, declared=original, anchor=saved, preview=preview_file):
        return check.compare(anchor, declared, parts=delivery, preview=preview)

    def replace(row):
        return [*parts[:37], row, *parts[38:]]

    relabeled = replace(("37", payload(37, 0)))
    alternate = manifest(parts, offer="motion-B")
    revised = manifest(parts, revision="rev-2")
    replacement = manifest(relabeled)
    cases = {
        "ordered": run(parts),
        "only_preview": run([]),
        "duplicate_id": run(replace(parts[0])),
        "relabeled": run(relabeled),
        "new_self_manifest": run(relabeled, replacement),
        "same_change_pre_agreed": run(relabeled, replacement, check.pin(replacement)),
        "different_offer": run(parts, alternate),
        "offer_B_correct_order": run(parts, alternate, check.pin(alternate)),
        "different_revision": run(parts, revised),
        "same_offer_other_order": run(parts, manifest(parts, order="sample-request-18")),
        "different_publisher": run(parts, manifest(parts, issuer="other-lab")),
        "reordered": run(list(reversed(parts))),
        "incorrect_preview": run(parts, preview=b"other"),
    }
    def brief(result):
        detail = result["package_coverage"]
        return dict(reason=result["reason"], preview=result["preview_integrity"],
                    package=detail["status"], **{k: detail[k] for k in
                        ("missing", "repeated", "changed") if k in detail and detail[k]})
    return dict(example=True, live_product=False, encoding="Canonical sorted-key compact ASCII JSON",
                rows="One file per i, one ASCII row per f, no header. i and f each run from 0 to 63.",
                formula="i,f,(17*i+f) mod 101 in decimal, commas, no spaces, LF after every row",
                order_A=json.loads(saved), order_B=json.loads(check.pin(alternate)),
                changed_slot=37, expected_sha256=sha256(parts[37][1]).hexdigest(),
                relabeled_sha256=sha256(relabeled[37][1]).hexdigest(),
                camera_freshness="unknown", decision="hold", authorized_actions=[],
                cases={name: brief(r) for name, r in cases.items()})


if __name__ == "__main__":
    print(json.dumps(toy(), indent=2))
