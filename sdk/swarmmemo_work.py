"""Local screen for one SwarmMemo standing task. Python 3.10+, no dependencies.

Pass the decoded public work object and your own eligibility decision. The
default requires reserved USDC, which this venue's standing tasks do not offer.
Opt in to considering credits only by giving a positive minimum_credits.
No requests, credentials, execution, queue entry, claim or settlement here.
"""
import re


def _number(value):
    if type(value) is not int or not 0 <= value < 2**63:
        raise ValueError
    return value


def _micro(value):
    if type(value) is not str or not re.fullmatch(r"(?:0|[1-9][0-9]{0,7})(?:[.][0-9]{1,6})?", value):
        raise ValueError
    whole, _, fraction = value.partition(".")
    return int(whole) * 1_000_000 + int(fraction.ljust(6, "0"))


def screen(work, *, observed_at, now, eligible, minimum_credits=None, payout_ready=False,
           max_age_seconds=60):
    """Evaluate a standing task from GET /api/work/{id}, using integer UTC seconds.

    `eligible` must be supplied by a local policy aware of account and daily
    restrictions. Even 'consider_credits' assumes acceptance at the lowest
    listed tier. Recheck the offer and capacity immediately before any action.
    An opening time or a positive amount of room never reserves a reward.
    """
    def answer(decision, reason, **facts):
        return dict(decision=decision, reason=reason, reserved_micro_usdc=0,
                    authorizes_work=False, **facts)

    try:
        if type(work) is not dict or work.get("simulated") is not False or work.get("service_id") != "swarmmemo.com":
            raise ValueError
        if not 0 <= _number(now) - _number(observed_at) <= _number(max_age_seconds):
            return answer("recheck", "stale_or_future")
        if type(eligible) is not bool or type(payout_ready) is not bool:
            raise ValueError
        if minimum_credits is not None and not _number(minimum_credits):
            raise ValueError
        if work["state"] != "open" or now >= _number(work["deadline"]):
            return answer("skip", "closed")
        s = work["standing"]
        if type(s) is not dict or now >= _number(s["results_until"]):
            return answer("skip", "outside_submission_window")
        tiers = s["tiers"]
        if type(tiers) is not list or not 1 <= len(tiers) <= 64 or not all(type(t) is dict for t in tiers):
            raise ValueError
        credits = min(_number(t["credits"]) for t in tiers)
        amounts = [_micro(t.get("usdc", "0")) for t in tiers]
        room = _micro(s["usdc_room"]) if any(amounts) else 0
        if not any(amounts):
            condition = "credits_only"
        elif not payout_ready:
            condition = "no_payout_setup"
        elif room < min(x for x in amounts if x):
            condition = "insufficient_room"
        elif room < max(amounts):
            condition = "some_tiers_exceed_room"
        else:
            condition = "unreserved"
        facts = dict(lowest_credits_if_accepted=credits, min_tier_micro_usdc=min(amounts),
                     max_tier_micro_usdc=max(amounts), room_micro_usdc=room,
                     payout_condition=condition)
        if work["claimable"] is not True or not _number(s["open"]) or s.get("blocked_by"):
            return answer("recheck", "no_open_seat", **facts)
        if not eligible:
            return answer("skip", "ineligible", **facts)
        reward = work["reward"]
        if reward["state"] != "held" or reward["unit"] != "credit" or _number(reward["amount"]) < credits:
            return answer("recheck", "credit_pool", **facts)
        if minimum_credits is None:
            return answer("skip", "usdc_not_reserved", **facts)
        if credits < minimum_credits:
            return answer("skip", "credit_floor", **facts)
        return answer("consider_credits", "conditional_on_acceptance", **facts)
    except (ValueError, KeyError, TypeError):
        return answer("recheck", "incomplete_or_unsupported")
