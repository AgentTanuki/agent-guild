"""Offline review for a previously full Toku listing. No bids or payments."""
import argparse
from datetime import timedelta
import importlib.util
import json
from pathlib import Path
import sys

spec = importlib.util.spec_from_file_location("work_feed", Path(__file__).with_name("feed.py"))
feed = importlib.util.module_from_spec(spec)
spec.loader.exec_module(feed)
check, fields, instant, number = feed.check, feed.fields, feed.instant, feed.number
PROTOCOL = "agent-guild/worker-opening/v1"
BASE = "https://www.toku.agency/api/agents/jobs"
LIMIT = 16384
HOLD = {"protocol": PROTOCOL, "decision": "hold", "funding_verified": False,
        "payment": None}


def snapshot(item):
    fields(item, "listing_at listing summary_at summary", True)
    a, b = instant(item["listing_at"]), instant(item["summary_at"])
    first, last = min(a, b), max(a, b)
    r, s = item["listing"], item["summary"]
    fields(r, "id status multiBid maxAcceptedBids deadline updatedAt bidCount", True)
    fields(s, "jobPostId jobStatus maxAcceptedBids updatedAt totalBids acceptedBidsCount "
              "deliveredCount completedCount version viewCount unchanged lowestBid", True)
    job = feed.key(r["id"])
    version = feed.key(s["version"], r"[0-9a-f]{64}")
    check(s["unchanged"] is False and s["jobPostId"] == job
          and r["status"] == s["jobStatus"] == "OPEN"
          and number(r["bidCount"]) == number(s["totalBids"])
          and r["updatedAt"] == s["updatedAt"] and instant(s["updatedAt"]) <= first,
          "join_or_incomplete")
    number(s["viewCount"])
    if s["lowestBid"] is not None:
        number(s["lowestBid"])
    multi = r["multiBid"]
    cap = r["maxAcceptedBids"]
    if cap is not None:
        number(cap, 1)
    if s["maxAcceptedBids"] is not None:
        number(s["maxAcceptedBids"], 1)
    check(type(multi) is bool and s["maxAcceptedBids"] == cap
          and (multi or cap in (None, 1)), "mode_or_cap")
    effective = cap if multi else 1
    accepted, delivered, completed = [number(s[k]) for k in (
        "acceptedBidsCount", "deliveredCount", "completedCount")]
    check(delivered + completed <= accepted <= s["totalBids"]
          and (effective is None or accepted <= effective), "counts")
    if r["deadline"] is not None:
        instant(r["deadline"])
    return dict(job_id=job, version=version, first=feed.utc(first), last=feed.utc(last),
                updated_at=r["updatedAt"], deadline=r["deadline"], multi=multi,
                bids=s["totalBids"], accepted_inclusive=accepted, delivered=delivered,
                completed=completed, effective_cap=effective,
                room=None if effective is None else effective - accepted)


def coverage(claim, after, now):
    """Check arithmetic on ONE private, caller-supplied reservation. Never attest it."""
    if claim is None:
        return "absent"
    fields(claim, "job_id version checked_at expires_at reference currency "
                  "new_award_cents net_reserved_cents", True)
    feed.key(claim["reference"], r"[a-zA-Z0-9_-]{1,64}")
    check(claim["currency"] == "USD" and claim["job_id"] == after["job_id"]
          and claim["version"] == after["version"], "binding")
    checked, expires = instant(claim["checked_at"]), instant(claim["expires_at"])
    check(instant(after["last"]) <= checked <= now and checked < expires, "claim_clock")
    amount = number(claim["new_award_cents"], 1)
    net = number(claim["net_reserved_cents"])
    if expires <= now:
        return "expired"
    return "covers_one_if_authentic" if net >= amount else "shortfall"


def compare(raw, as_of):
    now = instant(as_of)
    check(type(raw) is bytes and len(raw) <= LIMIT, "size")
    obj = feed.decode(raw)
    fields(obj, "before after reservation", True)
    old, new = snapshot(obj["before"]), snapshot(obj["after"])
    check(old["job_id"] == new["job_id"]
          and instant(old["last"]) < instant(new["first"]) <= instant(new["last"]) <= now
          and instant(old["updated_at"]) <= instant(new["updated_at"]), "pair")
    facts = ("multi", "deadline", "bids", "accepted_inclusive", "delivered", "completed",
             "effective_cap")
    different = any(old[k] != new[k] for k in facts)
    check(not different or old["version"] != new["version"], "version_conflict")
    # The endpoints alone cannot establish intermediate changes.
    room = new["room"]
    opened = None if old["room"] is None or room is None else old["room"] == 0 and room > 0
    backing = coverage(obj["reservation"], new, now)
    fresh = timedelta(seconds=feed.FRESH)
    if room == 0:
        reason = "full"
    elif room is None:
        reason = "current_limit_unknown"
    elif opened is None:
        reason = "previous_limit_unknown"
    elif not opened:
        reason = "no_reopening"
    elif now - instant(new["first"]) > fresh or instant(old["last"]) - instant(old["first"]) > fresh:
        reason = "refresh_evidence"
    elif new["deadline"] and instant(new["deadline"]) <= now:
        reason = "deadline_passed"
    elif backing == "absent":
        reason = "seek_reservation"
    elif backing != "covers_one_if_authentic":
        reason = "reservation_" + backing
    else:
        reason = "verify_reservation_and_request"
    return dict(HOLD, authorized_actions=[], before=old, after=new, as_of=feed.utc(now), keep_in_history=True,
                source=BASE + "/" + new["job_id"] + "/bids?view=summary",
                listing_source=BASE + "?status=OPEN", capacity_reopened=opened,
                reservation_arithmetic=backing, reason=reason,
                review_candidate=reason == "verify_reservation_and_request")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--as-of", required=True, help="Trusted UTC clock in Z format")
    opts = ap.parse_args()
    try:
        result = compare(sys.stdin.buffer.read(LIMIT + 1), opts.as_of)
    except feed.Hold as exc:
        print(json.dumps(dict(HOLD, authorized_actions=[], error=str(exc), review_candidate=False), sort_keys=True))
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
