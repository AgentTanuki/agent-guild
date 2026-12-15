"""Offline comparison of two bounded public Elgora / Base observations.

Use the companion reader to acquire public observations. A matching pair is
evidence about one block, never proof of an unpaid debt, an ability to collect,
a profit, or authority to spend. No keys, network, custody or claim construction.
Python 3.10+. Monetary quantities are integers in millionths of one USDC.
"""
from __future__ import annotations

import re

CHAIN = 8453
HUB = "0x8f80d1183cd983b01b0c9ac6777cc732ec9800de"
TOKEN = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"
SCHEME = "0x36d304993cb1575a2f9b8a0388b18aa5ec6d7a61"
PROVIDERS = ("https://mainnet.base.org", "https://base.drpc.org")
TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
CLAIMED = "0x4ec90e965519d92681267467f775ada5bd214aa92c0dc93d90a5e880ce9ed026"
MAX_JOBS = 32
MAX_AGE = 3600
MAX_INT = (1 << 53) - 1
AUTHORITY = dict(authorizes_claim=False, authorizes_payment=False, proves_delivery=False,
                 verifies_account_ownership=False, proves_revenue=False)


class Hold(ValueError):
    """The observation needs more evidence or a different profile."""


def need(condition, reason="inconsistent_snapshot"):
    if not condition:
        raise Hold(reason)


def _shape(obj, keys):
    need(type(obj) is dict and set(obj) == set(keys.split()), "unexpected_shape")


def uint(n, high=MAX_INT):
    need(type(n) is int and 0 <= n <= high, "invalid_integer")
    return n


def quantity(x):
    need(type(x) is str and re.fullmatch("0x(0|[1-9a-f][a-f0-9]{0,13})", x), "invalid_quantity")
    return uint(int(x, 16))


def fixed(x, count):
    need(type(x) is str and len(x) == 2*count+2 and re.fullmatch("0x[0-9a-f]+", x), "invalid_hex")
    return x


def digest(x):
    need(int(fixed(x, 32), 16) > 0, "empty_digest")
    return x


def word(n):
    return "0x%064x" % n


def _address(n):
    return "0x%040x" % uint(n, (1 << 160)-1)


def header(b):
    _shape(b, "number hash timestamp")
    need(quantity(b["number"]) > 0 and quantity(b["timestamp"]) > 0)
    digest(b["hash"])
    return b


def config(settings):
    """Check all six getters, including the token, fee denominator and job count."""
    _shape(settings, "ESCROW_TOKEN ESCROW_TOKEN_DECIMALS BPS_DENOMINATOR bountyCount payoutScheme paused")
    n = uint(int(fixed(settings["bountyCount"], 32), 16), MAX_JOBS)
    need(n > 0 and settings == dict(ESCROW_TOKEN=word(int(TOKEN, 16)), ESCROW_TOKEN_DECIMALS=word(6),
        BPS_DENOMINATOR=word(10000), bountyCount=word(n), payoutScheme=word(int(SCHEME, 16)),
        paused=word(0)), "unsupported_deployment")
    return n


def decode_job(raw, as_of):
    """Strict ABI subset of getBounty(uint256). No variable-length payout data."""
    uint(as_of)
    data = fixed(raw, 608)[2:]
    p = [int(data[i:i+64], 16) for i in range(0, len(data), 64)]
    (spec, gross, roster, poster, submit, judge, treasury, guardian, expires, scheme, fund, panel,
     offset, status, winner, calls, consensus, tail, size) = p
    need(offset == 416 and tail == 160 and size == 0, "unsupported_abi")
    for account in (poster, scheme, fund, panel):
        need(account != 0)
        _address(account)
    need(spec and roster and uint(gross) > 0 and _address(scheme) == SCHEME and
         treasury == 0 and guardian == 1000, "unsupported_terms")
    need(0 < uint(submit) < uint(judge) < uint(expires) and status in (0, 1, 2), "unsupported_job")
    need((status == 1) == bool(winner) and (status != 1 or calls > 0), "winner_mismatch")
    uint(calls)
    uint(consensus)
    need((consensus == 0 and status != 1) or submit <= consensus <= min(expires, as_of), "job_time")
    # For a pending job or poster allocation, the worker has no award.
    net = gross - (gross * guardian // 10000) if status == 1 else 0
    return dict(spec=word(spec), winner=_address(winner), same_poster=winner == poster,
                status=status, escrow=gross, net=net, consensus=consensus)


def _paid(job_id, terms, proof, head):
    """One direct claim. Bind the canonical transaction and both adjacent logs."""
    _shape(proof, "block receipt")
    b, r = proof["block"], proof["receipt"]
    _shape(b, "number hash timestamp transactions")
    header({k: b[k] for k in ("number", "hash", "timestamp")})
    height, ts = quantity(b["number"]), quantity(b["timestamp"])
    end = quantity(head["number"])
    need(0 < height <= end and terms["consensus"] <= ts <= quantity(head["timestamp"]), "block_time")
    need((height == end) == (b["hash"] == head["hash"]), "noncanonical_block")
    if height == end:
        need(b["timestamp"] == head["timestamp"])
    need(type(r) is dict and r["status"] == "0x1" and r["to"] == HUB, "wrong_transaction")
    tx = digest(r["transactionHash"])
    idx = quantity(r["transactionIndex"])
    txs = b["transactions"]
    need(type(txs) is list and 0 <= idx < len(txs) <= 4096 and txs[idx] == tx and
         txs.count(tx) == 1 and r["blockHash"] == b["hash"] and r["blockNumber"] == b["number"],
         "wrong_block")
    logs = r["logs"]
    need(type(logs) is list and len(logs) == 2, "unexpected_log_count")
    for log in logs:
        need(type(log) is dict and log["removed"] is False and all(log[k] == r[k] for k in
             ("blockHash", "blockNumber", "transactionHash", "transactionIndex")), "log_mismatch")
        if "blockTimestamp" in log:
            need(log["blockTimestamp"] == b["timestamp"], "log_time")
    moved, event = logs
    recipient = word(int(terms["winner"], 16))
    position = quantity(moved["logIndex"])
    need(quantity(event["logIndex"]) == position + 1 and
         moved["address"] == TOKEN and moved["topics"] == [TRANSFER, word(int(HUB, 16)), recipient]
         and event["address"] == HUB and event["topics"] == [CLAIMED, word(job_id), recipient]
         and moved["data"] == event["data"] == word(terms["net"]), "unmatched_transfer")
    return dict(block=height, block_hash=b["hash"], at=ts, tx=tx, tx_index=idx, log_index=position)


def _evidence(data, source, now):
    _shape(data, "provider chain finalized head config jobs")
    need(data["provider"] == source and data["chain"] == hex(CHAIN), "unexpected_source")
    head = header(data["head"])
    as_of = quantity(head["timestamp"])
    need(quantity(head["number"]) <= quantity(data["finalized"]), "not_finalized")
    need(0 <= uint(now) - as_of <= MAX_AGE, "clock_or_stale")
    count = config(data["config"])
    records = data["jobs"]
    need(type(records) is list and len(records) == count, "partial_coverage")
    rows = []
    seen = set()
    blocks = {}
    slots = set()
    for i, raw in enumerate(records):
        _shape(raw, "id bounty claimed payment")
        need(uint(raw["id"]) == i, "missing_or_repeated_id")
        t = decode_job(raw["bounty"], as_of)
        proof = raw["payment"]
        r = None
        if t["status"] != 1:
            need(raw["claimed"] is None and proof is None, "unrelated_payment")
            state = "no_winner" if t["status"] == 2 else "open_or_pending"
        else:
            claimed = int(fixed(raw["claimed"], 32), 16)
            need(claimed in (0, t["net"]), "unsupported_counter")
            if claimed == 0:
                need(proof is None, "counter_conflict")
                state = "review_award"
            elif proof is None:
                state = "needs_receipt"
            else:
                r = _paid(i, t, proof, head)
                need(r["tx"] not in seen, "repeated_transaction")
                seen.add(r["tx"])
                info = (r["block_hash"], r["at"])
                need(blocks.setdefault(r["block"], info) == info, "fork")
                for kind, pos in (("tx", r["tx_index"]), ("log", r["log_index"]),
                                  ("log", r["log_index"] + 1)):
                    slot = (r["block"], kind, pos)
                    need(slot not in slots, "position_conflict")
                    slots.add(slot)
                state = "transfer_matched"
        rows.append(dict(id=i, state=state, view=raw["bounty"], terms=t, position=r))
    return head, rows


def compare(left, right, *, now, pins=None):
    """Reconcile a whole bounded deployment. For a private subset pass local pins.

    A pin maps a job ID (int) to an independently saved (spec, winner) tuple of
    lower-case, 0x-prefixed public hex strings. Never obtain pins from this run.
    Results for either mode do not identify or authenticate account owners.
    Use a fresh, trusted UTC second as now. Prior snapshots can be independently
    reproduced using their observation time and cannot attest to current state.
    """
    try:
        head, inputs = _evidence(left, PROVIDERS[0], now)
        need((head, inputs) == _evidence(right, PROVIDERS[1], now), "readers_disagree")
        selected = pins is not None
        if selected:
            need(type(pins) is dict and 0 < len(pins) <= len(inputs), "invalid_pins")
            for i, pin in pins.items():
                need(uint(i) < len(inputs) and type(pin) is tuple and len(pin) == 2, "invalid_pins")
                t = inputs[i]["terms"]
                need(t["status"] == 1 and pin == (t["spec"], t["winner"]), "pin_mismatch")
        rows = []
        totals = dict(gross_awards=0, allocated=0, matched=0, counter_zero=0, without_receipt=0)
        for item in inputs:
            i, t, s = item["id"], item["terms"], item["state"]
            if selected and i not in pins:
                continue
            if t["status"] == 1:
                totals["gross_awards"] += t["escrow"]
                totals["allocated"] += t["net"]
                bucket = {"transfer_matched": "matched", "review_award": "counter_zero",
                          "needs_receipt": "without_receipt"}[s]
                totals[bucket] += t["net"]
            rows.append(dict(id=i, state=s, net=t["net"], position=item["position"],
                             same_poster=t["same_poster"] if t["status"] == 1 else None))
        for n in totals.values():
            uint(n)
        need(totals["allocated"] == totals["matched"] + totals["counter_zero"] + totals["without_receipt"])
        return dict(state="observed", scope="local_pins" if selected else "whole_deployment",
                    chain_id=CHAIN, hub=HUB, token=TOKEN, unit="micro_USDC", head=head,
                    jobs_checked=len(inputs), totals=totals, rows=rows, **AUTHORITY)
    except Hold as exc:
        return dict(state="hold", reason=str(exc), **AUTHORITY)
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError, IndexError, RecursionError):
        return dict(state="hold", reason="malformed_data", **AUTHORITY)



def changes(earlier, later, *, first_now, last_now):
    """Distinguish repeated observations, late proof and later transfer blocks.

    Supply the two original provider objects at each checkpoint, in provider order,
    with the UTC second each observation ended. Revalidates both complete batches.
    Number ordering and provider agreement do not independently prove ancestry.
    """
    try:
        for pair in (earlier, later):
            need(type(pair) in (tuple, list) and len(pair) == 2, "missing_pair")
        old = compare(*earlier, now=first_now)
        new = compare(*later, now=last_now)
        need(old["state"] == new["state"] == "observed", "invalid_observation")
        a, b = old["head"], new["head"]
        start = quantity(a["number"])
        end = quantity(b["number"])
        need(first_now <= last_now and start <= end and
             (a == b if start == end else
              a["hash"] != b["hash"] and quantity(a["timestamp"]) < quantity(b["timestamp"])),
             "invalid_order")
        need(old["jobs_checked"] <= new["jobs_checked"], "job_count_decreased")
        prior = earlier[0]["jobs"]
        current = later[0]["jobs"]
        if start == end:
            need(len(prior) == len(current), "inconsistent_head")
        groups = {"repeated": [], "earlier_receipt_found": [], "later_transfer": []}
        amounts = {k: 0 for k in groups}
        for row in new["rows"]:
            i, pos = row["id"], row["position"]
            if i < len(prior):
                p = old["rows"][i]
                past = p["state"]
                before, after = prior[i], current[i]
                if past == "open_or_pending" and start < end:
                    # The twelve static terms remain fixed even while the state changes.
                    need(before["bounty"][:770] == after["bounty"][:770], "terms_changed")
                else:
                    need(before["bounty"] == after["bounty"], "settled_job_changed")
                if start == end or past in ("needs_receipt", "transfer_matched"):
                    need(before["claimed"] == after["claimed"], "counter_changed")
                if past == "transfer_matched":
                    need(pos == p["position"], "lost_or_changed_receipt")
            else:
                past = "not_in_snapshot"
            if pos is None:
                continue
            if past == "transfer_matched":
                group = "repeated"
            elif pos["block"] <= start:
                need(past == "needs_receipt" and pos["at"] <= quantity(a["timestamp"]) and
                     (pos["block"] != start or
                      (pos["block_hash"] == a["hash"] and pos["at"] == quantity(a["timestamp"]))),
                     "prior_counter_conflict")
                group = "earlier_receipt_found"
            else:
                need(past in ("review_award", "open_or_pending", "not_in_snapshot")
                     and pos["at"] >= quantity(a["timestamp"]), "receipt_after_full_counter")
                group = "later_transfer"
            groups[group].append(i)
            amounts[group] += row["net"]
        need(sum(amounts.values()) == new["totals"]["matched"], "coverage")
        return dict(state="compared", unit="micro_USDC", earlier=a, later=b, ids=groups, amounts=amounts,
                    **AUTHORITY)
    except Hold as exc:
        return dict(state="hold", reason=str(exc), **AUTHORITY)
    except (KeyError, IndexError, TypeError, AttributeError, ValueError, RecursionError, OverflowError):
        return dict(state="hold", reason="malformed_data", **AUTHORITY)
