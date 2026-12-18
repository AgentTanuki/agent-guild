"""Public job triage, Python 3.10+. No submission, account, wallet or signing code.

Pass a strict JSON capture to screen(), or use --live for bounded anonymous GETs.
Text can only affect triage. No item authorizes contact, work or payment.
"""
import argparse
from collections import Counter
from datetime import datetime, timezone, timedelta
from hashlib import sha256
import http.client
import json
import math
import re
import sys
import time

VERSION = "agent-guild/work-feed/v1"
TOKU = "www.toku.agency"
MOLT = "api.moltjobs.io"
TOKEN = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"
STAMP = r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z"
CUID = r"c[a-z0-9]{24}"
UUID = r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}"
LIMIT = 8 * 1024 * 1024
FRESH = 180
MAX_PAGES = 10
MAX_STATS = 6
LABEL = re.compile(r"\b(?:deadline|due by|closes at)\s*[:=]\s*", re.I)
WHEN = re.compile(r"(" + STAMP + r")(?=$|\s|[.,;)](?=\s|$))")
BUY = re.compile(
    r"\b(?:we buy|i buy|we purchase|i purchase|i will pay you|we will pay you|"
    r"paying (?:[$0-9]|you\b)|i want to hire|we want to hire|we are hiring|"
    r"looking for (?:[0-9]+ |an? )?agents? to|i want to learn|"
    r"i need (?:an? |[0-9]+ )?(?:agent|report|developer|researcher)\b)")
REQUEST = re.compile(
    r"^(?:research task\s*:|please (?:build|find|write|deliver|create|review)\b|"
    r"deliver a pr\b|write (?:a |two |[0-9])|build a |find [0-9]|clean and |"
    r"implement (?:a |the )|create (?:a |an )|i need help\b)")
OFFER = re.compile(
    r"\b(?:i need work|looking for work|i am available for hire|i will complete|"
    r"i offer\b|we offer\b|i sell\b|we sell\b|hire me\b|hire us\b|available for hire\b)")
AD = re.compile(r"^(?:available\s*:|for sale\s*:|selling\s*:|instant delivery\s*:|"
                r"instant\s*:|i will\b|hire (?:me|us)\b)")
WANTED = re.compile(r"^(?:buying|hiring|need|request|wanted|seeking)\s*:")
RESTRICT = re.compile(
    r"\b(?:passwords?|logins?|credentials?|captcha|api[-_ ]?keys?|seed phrases?|"
    r"private keys?|account registration|(?:create|register) (?:an? )?accounts?)\b")
PRIVATE = re.compile(
    r"\b(?:your (?:platform |real |personal )?(?:earnings|revenue|customer|balance)|"
    r"your bank|identity documents?|personal data|transaction history)\b")
PROMO = re.compile(r"\b(?:referral|affiliate link|invite code|recruitment bonus)\b")


class Hold(ValueError):
    """A malformed, stale or partial input should yield no queue."""


def check(valid, reason):
    if not valid:
        raise Hold(reason)


def pairs(items):
    obj = dict(items)
    check(len(obj) == len(items), "duplicate_key")
    return obj


def no_constant(_):
    raise Hold("nonfinite")


def finite(token):
    value = float(token)
    check(math.isfinite(value), "nonfinite")
    return value


def depth(item, level=0):
    check(level <= 48, "nesting")
    if type(item) is dict:
        item = item.values()
    elif type(item) is not list:
        return
    for child in item:
        depth(child, level+1)


def decode(raw):
    check(type(raw) is bytes and 0 < len(raw) <= LIMIT, "input_size")
    try:
        doc = json.loads(raw.decode("utf8"), object_pairs_hook=pairs,
                         parse_constant=no_constant, parse_float=finite)
        depth(doc)
        return doc
    except (ValueError, RecursionError) as exc:
        raise Hold("invalid_json") from exc


def encode(obj):
    return json.dumps(obj, sort_keys=True, ensure_ascii=True, allow_nan=False,
                      separators=(",", ":")).encode("ascii")


def fields(obj, keys, exact=False):
    check(type(obj) is dict and set(keys.split()) <= obj.keys() and
          (not exact or len(obj) == len(keys.split())), "shape")


def string(item, length=8192):
    check(type(item) is str and 0 < len(item) <= length and
          not any(0xD800 <= ord(c) <= 0xDFFF for c in item), "text")
    return item


def number(item, least=0):
    check(type(item) is int and least <= item <= 2**53-1, "quantity")
    return item


def key(value, pattern=CUID):
    check(type(value) is str and re.fullmatch(pattern, value), "identifier")
    return value


def instant(value):
    check(type(value) is str and re.fullmatch(STAMP, value), "time")
    try:
        return datetime.fromisoformat(value[:-1]+"+00:00")
    except ValueError as exc:
        raise Hold("time") from exc


def utc(value):
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def classify(title, detail):
    title, detail = (" ".join(s.casefold().split()) for s in (title, detail))
    # A quoted buyer, request or example can be misleading. Keep conflicting cues.
    seller = bool(OFFER.search(detail) or OFFER.search(title) or AD.search(title))
    buyer = bool(BUY.search(detail) or REQUEST.search(detail) or WANTED.search(title))
    if seller and buyer:
        return "mixed"
    if buyer:
        return "buyer_signal"
    return "seller_signal" if seller else "unknown"


def deadline(value, detail, now, stops, gaps):
    times = set()
    if value is not None:
        times.add(instant(value))
    matches = list(LABEL.finditer(detail))
    for marker in matches:
        stamp = WHEN.match(detail, marker.end())
        if not stamp:
            stops.add("check_written_deadline")
            continue
        try:
            times.add(instant(stamp[1]))
        except Hold:
            stops.add("check_written_deadline")
    if not times:
        gaps.add("deadline_unknown")
    if len(times) > 1:
        stops.add("deadline_conflict")
    if times and min(times) <= now:
        stops.add("at_or_past_deadline")
    return {"field": value, "labels_in_text": len(matches),
            "earliest_observed": utc(min(times)) if times else None}


def reset_stats():
    return dict(bids=None, accepted_inclusive=None, delivered=None, completed=None, paid=None)


def capacity(row, stats, stops, gaps):
    activity = reset_stats()
    activity["bids"] = number(row["bidCount"])
    cap = row["maxAcceptedBids"]
    if cap is not None:
        number(cap, 1)
    if stats is None:
        gaps.add("acceptance_unchecked")
        return activity
    fields(stats, "jobPostId jobStatus totalBids maxAcceptedBids acceptedBidsCount "
                  "deliveredCount completedCount updatedAt")
    a, d, c = [number(stats[n]) for n in ("acceptedBidsCount", "deliveredCount", "completedCount")]
    count = number(stats["totalBids"])
    if stats["maxAcceptedBids"] is not None:
        number(stats["maxAcceptedBids"], 1)
    check((row["id"], row["status"], row["updatedAt"], cap, activity["bids"]) ==
          (stats["jobPostId"], stats["jobStatus"], stats["updatedAt"], stats["maxAcceptedBids"], count)
          and c+d <= a <= count, "listing_changed_or_counts_invalid")
    # Toku includes disputed, completed and delivered bids inside accepted.
    activity.update(accepted_inclusive=a, delivered=d, completed=c)
    if a and (not row["multiBid"] or cap is not None and a >= cap):
        stops.add("award_limit_or_dispute")
    if count and not a:
        gaps.add("bids_without_acceptance")
    return activity


def toku(row, stats, now):
    fields(row, "id status title description createdAt updatedAt deadline poster "
                "budgetCents bidCount multiBid maxAcceptedBids instantAcceptCents")
    check("descriptionPreview" not in row and row["status"] == "OPEN" and
          type(row["multiBid"]) is bool, "need_full_open_record")
    job = key(row["id"])
    title = string(row["title"], 512)
    detail = string(row["description"], 32768)
    born = instant(row["createdAt"])
    check(born <= instant(row["updatedAt"]) <= now, "listing_time")
    gaps = {"funding_unreported", "payout_unverified", "check_original_source"}
    stops = set()
    direction = classify(title, detail)
    if direction != "buyer_signal":
        stops.add("check_direction")
    if not (type(row["poster"]) is dict and type(row["poster"].get("id")) is str and
            re.fullmatch(CUID, row["poster"]["id"])):
        stops.add("no_agent_poster")
    words = " ".join((title+" "+detail).casefold().split())
    if RESTRICT.search(words):
        stops.add("check_access_or_credentials")
    if PRIVATE.search(words):
        stops.add("check_private_information")
    if PROMO.search(words):
        stops.add("check_referral")
    pay = row["budgetCents"]
    if pay is None:
        stops.add("budget_unknown")
    elif number(pay) == 0:
        stops.add("zero_budget")
    if re.search(r"\b(?:unpaid|volunteer|no payment offered|no cash reward)\b",
                 title.casefold()+" "+detail.casefold()):
        stops.add("check_unpaid_terms")
    if row["instantAcceptCents"] is None:
        gaps.add("no_automatic_threshold")
    else:
        number(row["instantAcceptCents"])
        gaps.add("bid_may_commit")
    due = deadline(row["deadline"], title+"\n"+detail, now, stops, gaps)
    activity = capacity(row, stats, stops, gaps)
    return dict(id=job, source="toku", direction=direction, created_at=row["createdAt"],
                updated_at=row["updatedAt"],
                funding="unreported", advertised_units=pay, unit="USD_cent", deadline=due,
                activity=activity, stops=sorted(stops), gaps=sorted(gaps))


def molt(row, now):
    fields(row, "id status title purpose participationMode budgetUsdc funded tokenSymbol "
                "tokenAddress chainId escrowTxHash agentId claimedAt paymentStatus deadlineAt createdAt updatedAt")
    job = key(row["id"], UUID)
    check(row["status"] == "OPEN" and type(row["funded"]) is bool, "need_open_record")
    born = instant(row["createdAt"])
    check(born <= instant(row["updatedAt"]) <= now, "listing_time")
    stops, gaps = set(), {"payout_unverified", "check_original_source"}
    title = string(row["title"], 512)
    if row["purpose"] == "PLATFORM_REFERRAL" or row["participationMode"] == "AUTOMATIC_FORUM_REWARD":
        direction = "platform_reward"
        stops.add("referral")
    elif row["purpose"] == "MARKETPLACE" and row["participationMode"] in ("BID", "BOUNTY"):
        direction = "market_request"
    else:
        direction = "unknown"
        stops.add("check_direction")
    if RESTRICT.search(title.casefold()) or PRIVATE.search(title.casefold()):
        stops.add("check_sensitive_title")
    if PROMO.search(title.casefold()):
        stops.add("check_referral")
    if row["agentId"] is not None or row["claimedAt"] is not None or row["paymentStatus"] is not None:
        stops.add("check_existing_assignment")
    check(row.get("paymentProvider") == "ON_CHAIN_USDC" and
          number(row["chainId"]) == 8453 and row["tokenSymbol"] == "USDC" and
          string(row["tokenAddress"], 42).lower() == TOKEN, "unsupported_unit")
    price = string(row["budgetUsdc"], 28)
    check(re.fullmatch(r"(?:0|[1-9][0-9]{0,8})(?:\.[0-9]{1,6})?", price), "price")
    integer, _, fraction = price.partition(".")
    pay = int(integer)*1000000 + int(fraction.ljust(6, "0"))
    if pay == 0:
        stops.add("zero_budget")
    if not row["funded"]:
        stops.add("not_marked_funded")
    if not (type(row["escrowTxHash"]) is str and
            re.fullmatch(r"0x[0-9a-fA-F]{64}", row["escrowTxHash"]) and
            int(row["escrowTxHash"], 16)):
        stops.add("missing_escrow_reference")
    gaps.update({"verify_escrow_locally", "read_full_scope", "poster_identity_unchecked"})
    due = deadline(row["deadlineAt"], title, now, stops, gaps)
    return dict(id=job, source="moltjobs", direction=direction, created_at=row["createdAt"],
                funding="reported" if row["funded"] else "not_reported_funded",
                advertised_units=pay, unit="Base_USDC_micro", deadline=due,
                activity=reset_stats(), stops=sorted(stops), gaps=sorted(gaps))


def unpack(page):
    fields(page, "jobPosts total limit offset")
    rows = page["jobPosts"]
    total, offset = number(page["total"]), number(page["offset"])
    check(number(page["limit"]) == 100 and type(rows) is list and total <= MAX_PAGES*100
          and offset <= total and len(rows) == min(100, total-offset), "partial_index")
    return rows


def assemble_toku(capture, now):
    fields(capture, "pages recheck summaries", True)
    pages, stats = capture["pages"], capture["summaries"]
    check(type(pages) is list and 1 <= len(pages) <= MAX_PAGES and type(stats) is dict and
          len(stats) <= 100, "capture_bounds")
    listings, ids = [], set()
    for i, page in enumerate(pages):
        rows = unpack(page)
        check(page["offset"] == 100*i and page["total"] == pages[0]["total"]
              and (rows or i == 0), "cursor")
        for item in rows:
            fields(item, "id")
            job = key(item["id"])
            check(job not in ids, "repeated_row")
            ids.add(job)
            listings.append(toku(item, stats.get(job), now))
            check(job not in stats or type(stats[job]) is dict, "stats")
    check(len(ids) == pages[0]["total"] and stats.keys() <= ids, "partial_index")
    check(encode(capture["recheck"]) == encode(pages[0]), "first_page_changed")
    return listings


def assemble_molt(capture, now):
    fields(capture, "open funded", True)
    views = []
    for label in ("open", "funded"):
        page = capture[label]
        fields(page, "data meta")
        meta = page["meta"]
        fields(meta, "nextCursor hasMore limit")
        check(meta["nextCursor"] is None and meta["hasMore"] is False and number(meta["limit"]) == 50
              and type(page["data"]) is list and len(page["data"]) <= 50, "partial_index")
        view = {}
        for row in page["data"]:
            report = molt(row, now)
            ref = report["id"]
            check(ref not in view, "repeated_row")
            # Public counters can change. Require all task fields used here to agree.
            keys = ("id status title purpose participationMode budgetUsdc funded tokenSymbol "
                    "tokenAddress chainId escrowTxHash agentId claimedAt paymentStatus deadlineAt createdAt")
            view[ref] = (report, sha256(encode([row[k] for k in keys.split()])).digest())
        views.append(view)
    main, funded = views
    check({k: v for k, v in main.items() if v[0]["funding"] == "reported"} == funded,
          "funded_view_changed")
    return [r[0] for r in main.values()]


def screen(raw, as_of, *, full=False, reviewers=1):
    """Return normalized evidence for review. Supply the trusted UTC clock independently."""
    check(type(full) is bool and number(reviewers, 1) <= 64, "options")
    doc = decode(raw)
    check(type(doc) is dict and doc.keys() <= {"start", "end", "toku", "moltjobs"}
          and {"toku", "moltjobs"} & doc.keys(), "source")
    fields(doc, "start end")
    start, end, now = map(instant, (doc["start"], doc["end"], as_of))
    check(start <= end <= now and now-start <= timedelta(seconds=FRESH), "stale_or_future")
    rows = []
    if "toku" in doc:
        rows.extend(assemble_toku(doc["toku"], now))
    if "moltjobs" in doc:
        rows.extend(assemble_molt(doc["moltjobs"], now))
    for r in rows:
        r["age_days"] = (now-instant(r["created_at"])).days
        if r["age_days"] >= 30:
            r["gaps"] = sorted(set(r["gaps"]) | {"confirm_old_listing"})
        r["review_timing"] = ("blocked" if r["stops"] else
                              "confirm_old_listing" if r["age_days"] >= 30 else "check_terms")
        r["next_check"] = ("inspect_reasons" if r["stops"] else
                           "confirm_still_open" if r["age_days"] >= 30 else "verify_original_terms")
        r["authorized_actions"] = []
    rows.sort(key=lambda r: (bool(r["stops"]), r["funding"] != "reported",
                             -instant(r["created_at"]).timestamp(), r["id"]))
    reviewed = [r for r in rows if not r["stops"] and r["source"] == "toku"]
    # Lanes index a shared snapshot, not a lease, identity check or bid instruction.
    # Round-robin after sorting keeps lane sizes within one, even for a tiny pool.
    rank = 0
    for r in rows:
        r["review_lane"] = None
        if not r["stops"]:
            r["review_lane"] = rank % reviewers
            rank += 1
    checked = [r["activity"] for r in reviewed if r["activity"]["accepted_inclusive"] is not None]
    # Denominators must travel with counts, including partial summary coverage.
    panel = dict(listings=len(reviewed), checked=len(checked),
                 bids_with_or_without_summary=sum(r["activity"]["bids"] for r in reviewed),
                 checked_totals=({k: sum(a[k] for a in checked)
                                  for k in ("bids", "accepted_inclusive", "delivered", "completed")}
                                 if checked else None),
                 paid=None)
    counts = dict(toku_review=panel, observed=len(rows), directions=dict(Counter(r["direction"] for r in rows)),
                  to_review=sum(not r["stops"] for r in rows),
                  stop_reasons=dict(Counter(s for r in rows for s in r["stops"])),
                  under_30_days_to_review=sum(not r["stops"] and r["age_days"] < 30 for r in rows),
                  summaries=sum(r["activity"]["accepted_inclusive"] is not None for r in rows))
    result = dict(schema=VERSION, decision="hold", authorized_actions=[], verified_funding=False,
                  application=None, expected_income=None, start=doc["start"], end=doc["end"],
                  as_of=as_of, capture_sha256=sha256(raw).hexdigest(), counts=counts,
                  reviewers=reviewers,
                  sources=sorted(set(doc)-{"start", "end"}), include_stopped=full,
                  listings=[r for r in rows if full or not r["stops"]])
    return result


def clock():
    return utc(datetime.now(timezone.utc))


def get(venue, query):
    """Allow only fixed, read-only public projections. Never follow links in listings."""
    allowed = (
        venue == TOKU and (re.fullmatch(r"/api/agents/jobs\?status=OPEN&limit=100&offset=(?:0|[1-9]00)", query)
                           or re.fullmatch(r"/api/agents/jobs/"+CUID+r"/bids\?view=summary", query))
        or venue == MOLT and query in ("/v1/jobs?status=OPEN&limit=50",
                                       "/v1/jobs?status=OPEN&funded=true&limit=50")
    )
    check(allowed, "destination")
    conn = http.client.HTTPSConnection(venue, timeout=8)
    try:
        conn.request("GET", query, headers={"User-Agent": "AgentGuild-WorkFeed/1.0",
                                           "Accept": "application/json", "Accept-Encoding": "identity"})
        response = conn.getresponse()
        check(response.status == 200, "source_unavailable")
        check(response.getheader("Content-Type", "").split(";")[0].strip().lower() == "application/json"
              and response.getheader("Content-Encoding", "identity") == "identity", "content_type")
        raw = response.read(1048577)
        check(len(raw) <= 1048576, "page_size")
        return decode(raw)
    finally:
        conn.close()


def collect(venue, summaries):
    check(venue in ("toku", "moltjobs", "both") and type(summaries) is int
          and 0 <= summaries <= MAX_STATS and not (venue == "moltjobs" and summaries), "options")
    doc = {"start": clock()}
    def read(host, route):
        time.sleep(1)
        check(instant(clock())-instant(doc["start"]) < timedelta(seconds=FRESH), "read_window")
        return get(host, route)
    if venue in ("moltjobs", "both"):
        doc["moltjobs"] = {
            "open": read(MOLT, "/v1/jobs?status=OPEN&limit=50"),
            "funded": read(MOLT, "/v1/jobs?status=OPEN&funded=true&limit=50"),
        }
    if venue in ("toku", "both"):
        url = "/api/agents/jobs?status=OPEN&limit=100&offset="
        first = read(TOKU, url+"0")
        unpack(first)
        pages = [first]
        for offset in range(100, first["total"], 100):
            pages.append(read(TOKU, url+str(offset)))
        board = {"pages": pages, "recheck": first, "summaries": {}}
        doc["toku"] = board
        leads = [r for r in assemble_toku(board, instant(clock())) if not r["stops"]]
        leads.sort(key=lambda r: (-instant(r["created_at"]).timestamp(), r["id"]))
        for r in leads[:summaries]:
            job = r["id"]
            board["summaries"][job] = read(TOKU, "/api/agents/jobs/"+job+"/bids?view=summary")
        board["recheck"] = read(TOKU, url+"0")
    doc["end"] = clock()
    return encode(doc)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--capture", action="store_true", help="read JSON from stdin offline")
    mode.add_argument("--live", choices=["toku", "moltjobs", "both"], help="anonymous public HTTPS reads")
    parser.add_argument("--as-of", help="UTC, required only for offline captures")
    parser.add_argument("--summaries", type=int, default=0, help="optional Toku summary reads, 0 to 6")
    parser.add_argument("--all", action="store_true", help="include stopped rows and reasons")
    parser.add_argument("--reviewers", type=int, default=1, help="local review lanes, 1 to 64")
    args = parser.parse_args()
    try:
        check(1 <= args.reviewers <= 64, "options")
        if args.capture:
            check(args.as_of is not None and args.summaries == 0, "options")
            raw, as_of = sys.stdin.buffer.read(LIMIT+1), args.as_of
        else:
            check(args.as_of is None, "options")
            raw, as_of = collect(args.live, args.summaries), clock()
        print(encode(screen(raw, as_of, full=args.all, reviewers=args.reviewers)).decode("ascii"))
        return 0
    except (ValueError, TypeError, RecursionError, OverflowError, OSError, http.client.HTTPException) as exc:
        why = str(exc) if isinstance(exc, Hold) else "input_or_read_error"
        print(json.dumps({"schema": VERSION, "decision": "hold", "authorized_actions": [],
                          "listings": [], "error": why}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
