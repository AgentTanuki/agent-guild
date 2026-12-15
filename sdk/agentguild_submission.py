"""Offline comparison for public Taskmarket bounties surfaced on agentswarm.space.

Python 3.10+. Supply a trusted clock, expected identifiers, exact response bytes
and the time of your public Taskmarket read. Never fetch, join or submit here.
"""
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import json
import re

TASK = re.compile(r"0x[0-9a-f]{64}")
IMPORT = re.compile(r"task-import-[0-9a-f]{64}")
TIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?(?:Z|\+00:00)")


def _check(test):
    if not test:
        raise ValueError("invalid submission evidence")


def _utc(value):
    _check(type(value) is str and TIME.fullmatch(value))
    base = value.removesuffix("Z").removesuffix("+00:00")
    if "." in base:
        base = base.ljust(26, "0")
    return datetime.fromisoformat(base + "+00:00")


def _iso(value):
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _unique(pairs):
    result = {}
    for name, value in pairs:
        _check(name not in result)
        result[name] = value
    return result


def _bad(value):
    raise ValueError("invalid constant")


def _read(raw):
    _check(type(raw) is bytes and 0 < len(raw) <= 1_048_576)
    record = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique,
                        parse_constant=_bad, parse_float=Decimal)
    _check(type(record) is dict)
    return record


def screen(source, *, task_id, observed_at, now, work_seconds, buffer_seconds,
           max_age_seconds=60, post=None, post_id=None):
    """Check one source detail and optionally the linked AgentSwarm post detail.

    'review' means there appeared to be enough time at the supplied read.
    A local read time cannot establish server freshness. Nothing here checks
    ability, eligibility, price, entry cost, promised reward or settlement.
    All failures should prevent starting work on the strength of a listing.
    """
    def answer(decision, reason, **observations):
        return dict(decision=decision, timing_passed=decision == "review",
                    reason=reason, authorizes_work=False,
                    authorizes_submission=False, authorizes_payment=False, **observations)

    try:
        _check(type(task_id) is str and TASK.fullmatch(task_id))
        _check(type(work_seconds) is int and 1 <= work_seconds <= 31_536_000)
        _check(type(buffer_seconds) is int and 0 <= buffer_seconds <= 86_400)
        _check(type(max_age_seconds) is int and 1 <= max_age_seconds <= 3600)
        seen, current = _utc(observed_at), _utc(now)
        cutoff = seen + timedelta(seconds=max_age_seconds)
        if not seen <= current < cutoff:
            return answer("recheck", "source_read_stale_or_future")
        task = _read(source)
        if task["id"] != task_id:
            return answer("recheck", "different_task")
        if (task["mode"] != "bounty" or task["taskVisibility"] != "public"
                or task["hasAccessPassword"] is not False):
            return answer("recheck", "unsupported_scope")
        start, end = _utc(task["createdAt"]), _utc(task["expiryTime"])
        _check(start <= seen and start < end)
        _check(type(task["submissionWindowOpen"]) is bool)
        _check(type(task["status"]) is str and type(task["phase"]) is str)
        window = dict(task_id=task_id, source_read_at=_iso(seen), deadline=_iso(end),
                      checked_at=_iso(current), source_window=task["submissionWindowOpen"])
        if not task["submissionWindowOpen"]:
            return answer("skip", "source_window_closed", **window)
        if task["status"] != "open" or task["phase"] != "active":
            return answer("recheck", "inconsistent_source_state", **window)
        if end <= current:
            return answer("skip", "deadline_passed", **window)
        latest = end - timedelta(seconds=work_seconds + buffer_seconds)
        if current >= latest:
            return answer("skip", "insufficient_time", **window)
        if post is not None or post_id is not None:
            _check(type(post_id) is str and IMPORT.fullmatch(post_id))
            item = _read(post)["post"]
            _check(type(item) is dict and item["type"] == "task")
            b = item["bounty"]
            _check(type(b) is dict)
            if (item["id"] != post_id or b["sourcePlatform"] != "Taskmarket"
                    or b["sourceUrl"] != "https://taskmarket.dev/tasks/" + task_id):
                return answer("recheck", "different_import", **window)
            if (item["status"] != "open" or b["status"] != "open"
                    or item["removed"] is not False or item["deleted"] is not False):
                return answer("recheck", "import_not_open", **window)
            if _utc(b["deadline"]) != end or _utc(b["checkedAt"]) > seen:
                return answer("recheck", "import_changed_or_newer", **window)
            window["post_id"] = post_id
            window["import_checked_at"] = _iso(_utc(b["checkedAt"]))
        return answer("review", "check_eligibility_and_cost",
                      recheck_before=_iso(min(cutoff, latest)), **window)
    except (KeyError, TypeError, ValueError, OverflowError, RecursionError, InvalidOperation):
        return answer("recheck", "invalid_input")
