"""Row-local shortlist of externally checked facts. No network or payment action.

Give one venue's dated board view as UTF-8 bytes, plus your independent UTC
second. Use opaque IDs. The file next to this script is an invented example.
"""
import json
from pathlib import Path
import re

ASSET = "eip155:8453/erc20:0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"
REQUIRED = set("listing_id revision slot_open eligible no_upfront_cost asset_seen payout_ready "
               "funding_verified net_awarded transfer_seen earlier_result expires_at".split())
FLAGS = ("slot_open", "eligible", "no_upfront_cost", "payout_ready", "funding_verified", "earlier_result")
NO = dict(authorizes_work=False, authorizes_payment=False, proves_revenue=False)


def need(v):
    if not v:
        raise ValueError("invalid input")


def number(n):
    need(type(n) is int and 0 < n < 2**53)
    return n


def label(s):
    need(type(s) is str and re.fullmatch("[a-zA-Z0-9_.-]{1,96}", s))
    return s


def unique(entries):
    d = dict(entries)
    need(len(d) == len(entries))
    return d


def invalid(_):
    raise ValueError("unsupported numeric form")


def joint(*values):
    if False in values:
        return False
    return None if None in values else True


def one(row, *, now, at, valid_until):
    need(type(row) is dict and set(row) == REQUIRED)
    identity = label(row["listing_id"])
    revision = label(row["revision"])
    for k in FLAGS:
        need(type(row[k]) is bool or row[k] is None)
    asset = row["asset_seen"]
    need(asset in (None, "credits", ASSET))
    amount = row["net_awarded"]
    if amount is not None:
        need(asset == ASSET)
        number(amount)
    sent = row["transfer_seen"]
    # True means a caller has separately verified the matched transfer.
    # Missing evidence stays unknown, never a statement that no payment happened.
    need(sent is None or (sent is True and amount is not None))
    expires = row["expires_at"]
    if expires is not None:
        number(expires)
    timely = now < expires if expires is not None else None
    eligible = joint(row["slot_open"], row["eligible"], row["no_upfront_cost"], timely)
    fresh = at <= now < valid_until
    entry = eligible if fresh else None
    if not fresh:
        action = "refresh"
    elif row["earlier_result"] is True or (row["slot_open"] is True and amount is not None):
        action = "reconcile_revision"
    elif sent:
        action = "transfer_reported"
    elif amount is not None:
        action = "seek_transfer_evidence"
    elif entry is False:
        action = "ineligible"
    elif asset == "credits":
        action = "credits_only"
    elif (entry is True and asset == ASSET and row["funding_verified"] is True
          and row["payout_ready"] is True and row["earlier_result"] is False):
        action = "recheck_terms"
    else:
        action = "hold"
    return dict(listing_id=identity, revision=revision, asset_seen=asset, can_enter=entry,
                net_awarded=amount, transfer_seen=sent, action=action)


def screen(raw, *, now):
    """Preflight at most 128 unique listings from a single snapshot and venue."""
    try:
        need(type(raw) is bytes and 0 < len(raw) <= 131072)
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=unique,
                          parse_constant=invalid, parse_float=invalid)
        need(type(data) is dict and set(data) == {"venue", "observed_at", "valid_until", "rows"})
        name = label(data["venue"])
        start = number(data["observed_at"])
        end = number(data["valid_until"])
        need(0 < end-start <= 300 and type(data["rows"]) is list and 0 < len(data["rows"]) <= 128)
        answers = [one(r, now=number(now), at=start, valid_until=end) for r in data["rows"]]
        need(len({r["listing_id"] for r in answers}) == len(answers))
        # Select after the full row decision. Never OR fields across the board.
        ids = [r["listing_id"] for r in answers if r["action"] == "recheck_terms"]
        return dict(state="screened", venue=name, rows=answers, recheck_ids=ids, **NO)
    except (ValueError, TypeError, RecursionError, KeyError, OverflowError):
        return dict(state="hold", **NO)


if __name__ == "__main__":
    demo = Path(__file__).with_name("board.json").read_bytes()
    ans = screen(demo, now=1_800_000_001)
    if ans.get("recheck_ids") != ["E"]:
        raise ValueError("invalid fixture")
    print(json.dumps(dict(synthetic=True, **ans), sort_keys=True))
