"""Offline counterexample for an elapsed reservation with a late receipt.

This is a comparison of hypothetical *authenticated* local records. No signature
verification, clock sync, inventory control, transfers, storage or communication.
All times are integer seconds in one trusted clock. IDs stand for private bindings.
"""

import hashlib
import json


def check(condition):
    if not condition:
        raise ValueError("unknown, incomplete or inconsistent local record")


def positive(n):
    return type(n) is int and 0 < n <= 2**53 - 1


def fields(obj, names):
    check(type(obj) is dict and set(obj) == set(names.split()))


def version(obj):
    # Internal fingerprint of the restricted integer / ASCII example only.
    data = json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("ascii")
    return hashlib.sha256(b"AG late observation v1\n" + data).hexdigest()


def compare(close, records, as_of):
    """Compare one full retained case. Do not merge decisions or apply side effects."""
    fields(close, "case first cutoff released successor accepted destinations policy")
    check(all(positive(close[k]) for k in ("case","first","cutoff","released","successor","accepted")))
    check(positive(as_of) and close["first"] != close["successor"])
    check(close["cutoff"] <= close["released"] <= close["accepted"] <= as_of)
    check(close["policy"] in ("return_if_displaced", "unresolved"))
    copies = close["destinations"]
    check(type(copies) is list and 0 < len(copies) <= 32 and all(map(positive, copies)))
    check(sorted(set(copies)) == copies)
    check(type(records) is list and len(records) <= 128)
    payment, updates = None, []
    for r in records:
        check(type(r) is dict and positive(r.get("case")) and r["case"] == close["case"])
        if r.get("kind") == "payment":
            fields(r, "kind case order event earliest latest learned")
            check(all(positive(r[k]) for k in ("order","event","earliest","latest","learned")))
            check(r["order"] == close["first"] and r["earliest"] <= r["latest"] <= r["learned"] <= as_of)
            check(close["accepted"] < r["learned"] and (payment is None or payment == r))
            payment = r
        else:
            fields(r, "kind case copy revision attempt at")
            check(positive(r["copy"]) and r["copy"] in copies and positive(r["attempt"]))
            check(r["kind"] in ("sent", "applied", "unreachable") and positive(r["at"]) and r["at"] <= as_of)
            digest = r["revision"]
            check(type(digest) is str and len(digest) == 64 and all(c in "0123456789abcdef" for c in digest))
            updates.append(r)

    output = dict(original=version(close), original_at_cutoff="receipt_unconfirmed",
                  successor="preserve_existing_booking", first_payment="unknown",
                  remedy="unresolved", wallet_return_verified=False, authorizes_spend=False,
                  authorizes_refund=False, authorizes_release=False, authorizes_rebooking=False,
                  correction=None, copies=[], all_applied=False, other_revisions=0)
    if payment is None:
        check(not updates)
        return output

    timing = ("by_cutoff" if payment["latest"] <= close["cutoff"] else
              "after_cutoff" if payment["earliest"] > close["cutoff"] else "uncertain")
    remedy = ("return_due_under_fixture" if close["policy"] == "return_if_displaced"
              else "unresolved")
    amendment = dict(supersedes=output["original"], payment=payment, timing=timing, remedy=remedy)
    digest = version(amendment)
    output.update(first_payment=timing, remedy=remedy, correction=digest,
                  earliest=payment["earliest"], latest=payment["latest"], learned=payment["learned"])

    # Acknowledgement means this exact private destination applied this revision.
    # Receiving an HTTP 200, sending a notice or editing a different copy won't do.
    attempts = {}
    others = set()
    for r in updates:
        if r["revision"] != digest:
            others.add(version(r))
            continue
        check(r["at"] >= payment["learned"])
        key = (r["copy"], r["attempt"])
        history = attempts.setdefault(key, {})
        check(history.setdefault(r["kind"], r["at"]) == r["at"])
    output["other_revisions"] = len(others)
    for copy in copies:
        states = set()
        for (target, _), history in attempts.items():
            if target != copy:
                continue
            check("sent" in history and len(history) <= 2)
            check(min(history.values()) == history["sent"])
            states.add("applied" if "applied" in history else
                       "unreachable" if "unreachable" in history else "sent")
        state = next((x for x in ("applied", "sent", "unreachable") if x in states), "pending")
        output["copies"].append(dict(copy=copy, state=state))
    output["all_applied"] = all(row["state"] == "applied" for row in output["copies"])
    return output
