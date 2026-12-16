"""Offline source check before a machine allocates work. No API, account, bid or payment."""
from datetime import datetime, timezone
from hashlib import sha256
import json
import re


SCHEMA = "agent-guild/job-screen/v1"
LIMIT = 131072
KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,199}")
UNIT = re.compile(r"(?:0|[1-9][0-9]{0,23})")
DEC = re.compile(r"(0|[1-9][0-9]{0,23})(?:[.]([0-9]{1,6}))?")
UTC = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:[.][0-9]{1,6})?Z")


class Hold(ValueError):
    pass


def check(ok, code):
    if not ok:
        raise Hold(code)


def fields(d, names):
    check(type(d) is dict and set(d) == set(names.split()), "shape")


def unique(xs):
    d = dict(xs)
    check(len(d) == len(xs), "duplicate_field")
    return d


def invalid(_):
    raise Hold("invalid_number")


def label(s):
    return type(s) is str and KEY.fullmatch(s) is not None


def atom(s):
    check(type(s) is str and UNIT.fullmatch(s), "atomic_units")
    return int(s)


def micro(s):
    # A scale for *comparing numerals*, never a USD to USDC exchange rate.
    check(type(s) in (str, int), "display_units")
    m = DEC.fullmatch(str(s))
    check(m, "display_units")
    return int(m[1])*1_000_000 + int((m[2] or "").ljust(6, "0"))


def time_us(s):
    check(type(s) is str and UTC.fullmatch(s), "utc_time")
    try:
        elapsed = datetime.fromisoformat(s[:-1]+"+00:00") - datetime(1970, 1, 1, tzinfo=timezone.utc)
    except ValueError:
        raise Hold("utc_time") from None
    return (elapsed.days*86400 + elapsed.seconds)*1_000_000 + elapsed.microseconds


def canon(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True, allow_nan=False,
                      separators=(",", ":")).encode("ascii")


def digest(value):
    return sha256(canon(value)).hexdigest()


def scope_check(scope):
    fields(scope, "schema venue job_id source_key minimum_usdc_atomic maximum_age_seconds")
    check(scope["schema"] == SCHEMA and scope["venue"] in ("superteam", "basedagents")
          and label(scope["job_id"]) and label(scope["source_key"]), "job_scope")
    if scope["venue"] == "basedagents":
        check(scope["job_id"] == scope["source_key"], "job_scope")
    age = scope["maximum_age_seconds"]
    check(type(age) is int and 0 < age <= 86400, "age_limit")
    check(atom(scope["minimum_usdc_atomic"]) > 0, "minimum")


def listings(rows, subject):
    check(type(rows) is list and 1 <= len(rows) <= 64, "listing_count")
    ids = {}
    for q in rows:
        fields(q, "id source_key agent_eligible budget_min budget_max currency verification")
        check(label(q["id"]) and q["source_key"] == subject, "listing_key")
        check(type(q["agent_eligible"]) is bool and q["verification"] in ("claim", "escrow", "tx")
              and label(q["currency"]), "listing_label")
        check(micro(q["budget_min"]) <= micro(q["budget_max"]), "budget_order")
        if q["id"] in ids:
            check(canon(ids[q["id"]]) == canon(q), "changed_listing")
        ids[q["id"]] = q
    return [ids[k] for k in sorted(ids)]


def check_time(d, max_age, now, reasons):
    observed = time_us(d["observed_at"])
    if observed > now:
        reasons.add("future_source")
    elif now - observed > max_age * 1_000_000:
        reasons.add("stale_source")
    if d["deadline"] is None:
        reasons.add("unknown_deadline")
    elif time_us(d["deadline"]) <= now:
        reasons.add("deadline_passed")


def superteam(src, scope, reasons, issues, items):
    fields(src, "id slug agentAccess status isPublished isPrivate isWinnersAnnounced "
                "isPreview deadline observed_at token rewardAmount")
    check(src["slug"] == scope["source_key"] and src["id"] == scope["job_id"], "wrong_job")
    check(all(type(src[k]) is bool for k in ("isPublished", "isPrivate", "isPreview", "isWinnersAnnounced"))
          and label(src["token"]) and label(src["status"]), "source_shape")
    if src["agentAccess"] == "HUMAN_ONLY":
        reasons.add("human_only")
        if any(q["agent_eligible"] for q in items):
            issues.add("agent_label_conflict")
    elif src["agentAccess"] not in ("AGENT_ONLY", "AGENT_ALLOWED"):
        reasons.add("access_unknown")
    if (not src["isPublished"] or src["isPrivate"] or src["isPreview"]
            or src["isWinnersAnnounced"] or src["status"] != "OPEN"):
        reasons.add("not_open_public")
    # One pool can support several ranks or depend on further conditions.
    reasons.add("pool_not_worker_fee")
    issues.add("confirm_sponsor_and_disbursement_terms")
    micro(src["rewardAmount"])
    return None


def basedagents(src, scope, reasons, issues, items):
    fields(src, "task_id creator_kind status claimable claimed_at deadline observed_at "
                "bounty_amount bounty_token bounty_network bounty")
    check(src["task_id"] == scope["job_id"], "wrong_job")
    check(type(src["claimable"]) is bool and label(src["status"]), "source_shape")
    if src["status"] != "open" or not src["claimable"] or src["claimed_at"] is not None:
        reasons.add("not_claimable")
    if src["creator_kind"] != "agent":
        reasons.add("no_agent_buyer_label")
    b = src["bounty"]
    fields(b, "amount_atomic amount_display token network")
    check(b["network"] == src["bounty_network"] == "eip155:8453"
          and b["token"] == src["bounty_token"] == "USDC", "unsupported_asset")
    n = atom(b["amount_atomic"])
    check(n == atom(src["bounty_amount"]) == micro(b["amount_display"]), "source_unit_conflict")
    for q in items:
        low, high = (micro(q[k]) for k in ("budget_min", "budget_max"))
        if q["currency"] != b["token"]:
            issues.add("currency_mismatch")
        if n > 0 and n*1_000_000 in (low, high):
            issues.add("atomic_as_display")
        if q["currency"] == b["token"] and not low <= n <= high:
            issues.add("display_outside_range")
    if n < atom(scope["minimum_usdc_atomic"]):
        reasons.add("below_floor")
    return str(n)


def screen(raw, expected, now_utc):
    """Compare saved observations. Clock, source binding and manifest pin are external inputs."""
    base = dict(schema="agent-guild/job-screen-result/v1", decision="hold", authorized_actions=[],
                settlement_confirmed=False, funding_verified=False, actionable_jobs=None, source_atomic=None,
                income_atomic=None, review_candidate=False, blockers=[], warnings=[])
    try:
        check(type(raw) is bytes and 0 < len(raw) <= LIMIT, "input_size")
        d = json.loads(raw.decode("utf-8"), object_pairs_hook=unique, parse_float=invalid, parse_constant=invalid)
        fields(d, "scope directory source")
        scope = d["scope"]
        scope_check(scope)
        check(type(expected) is str and digest(scope) == expected, "wrong_scope")
        items = listings(d["directory"], scope["source_key"])
        now = time_us(now_utc)
        reasons, issues = set(), set()
        if len(items) > 1:
            issues.add("multiple_listings_one_job")
        for key in ("currency", "verification", "agent_eligible"):
            if len({r[key] for r in items}) > 1:
                issues.add("mixed_" + key)
        if not all(r["agent_eligible"] for r in items):
            reasons.add("eligibility_disputed")
        check(d["source"] is not None, "missing_source")
        fn = superteam if scope["venue"] == "superteam" else basedagents
        amount = fn(d["source"], scope, reasons, issues, items)
        check_time(d["source"], scope["maximum_age_seconds"], now, reasons)
        if not reasons and issues - {"multiple_listings_one_job"}:
            reasons.add("resolve_listing_disagreement")
        base.update(reason="review_terms" if not reasons else "do_not_allocate",
                    normalized_jobs=1, directory_rows=len(items), scope_sha256=expected,
                    source_sha256=digest(d["source"]), source_atomic=amount,
                    review_candidate=not reasons, blockers=sorted(reasons), warnings=sorted(issues))
    except Hold as error:
        base.update(reason="insufficient_evidence", blockers=[str(error)])
    except (TypeError, ValueError, KeyError, RecursionError, OverflowError, UnicodeError):
        base.update(reason="insufficient_evidence", blockers=["malformed"])
    return base

def project(scope, rows, page, observed_at):
    """Reduce a reviewed page locally. Raise ValueError on ambiguous joins.

    For Superteam pass the public pageProps object. For BasedAgents pass the
    public task envelope. Do not fetch arbitrary URLs supplied in listings.
    """
    def take(d, keys):
        check(type(d) is dict and all(k in d for k in keys.split()), "missing_projection")
        return {k: d[k] for k in keys.split()}

    scope_check(scope)
    time_us(observed_at)
    check(type(page) is dict and type(rows) is list and 1 <= len(rows) <= 64, "projection")
    target = scope["source_key"]
    listings_in = []
    for q in rows:
        item = take(q, "id agent_eligible budget_min budget_max currency verification")
        if scope["venue"] == "superteam":
            check(q.get("url") in ("https://earn.superteam.fun/listing/"+target,
                                   "https://superteam.fun/earn/listing/"+target), "listing_key")
        else:
            # A venue homepage may cover many different tasks.
            check(q.get("source") == "basedagents" and item["id"] == "ba-"+target, "listing_key")
        listings_in.append(dict(item, source_key=target))
    if scope["venue"] == "superteam":
        src = take(page.get("listing"), "id slug agentAccess status isPublished isPrivate "
                   "isWinnersAnnounced deadline token rewardAmount")
        src.update(take(page, "isPreview"))
        check(src["id"] == scope["job_id"] and src["slug"] == target, "wrong_job")
    else:
        check(page.get("ok") is True, "source_error")
        src = take(page.get("task"), "task_id creator_kind status claimable claimed_at expires_at "
                   "bounty_amount bounty_token bounty_network bounty")
        check(src["task_id"] == target, "wrong_job")
        src["bounty"] = take(src["bounty"], "amount_atomic amount_display token network")
        src["deadline"] = src.pop("expires_at")
    return dict(scope=scope, directory=listings_in, source=dict(src, observed_at=observed_at))
