"""Read-only comparison of 1F916 direct commissions. Python 3.10+, no dependencies.

Compare an offer detail and a listing detail from a trusted acquisition path.
Neither their hashes nor a reported payment prove authorization, debt or service.
All monetary values are integer micro-USDC. No I/O, network or wallet operations.
"""
from __future__ import annotations

import hashlib
import json
import re

TOKEN = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"
OFFER = ("version seller title terms amount_atomic chain_id token "
         "delivery_window_seconds expiry commit_nonce").split()
LISTING = ("funder title condition amount_atomic verifier_price_atomic max_verifiers max_awards "
           "funding_mode settlement_mode automatic_check submission_deadline requester_timeout_seconds "
           "award_on_timeout award_ttl_seconds payable_ttl_seconds chain_id token expiry funder_address "
           "funds_seen_atomic funds_checked_at funds_block_number commit_nonce created_at").split()


class Incomplete(ValueError):
    """Stop. A missing, changed, unsupported or conflicting record is not a zero."""


def check(value, reason):
    if not value:
        raise Incomplete(reason)


def number(value):
    check(type(value) is int and 0 < value < 2**53, "positive safe integer required")
    return value


def handle(value):
    check(type(value) is str and re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", value), "handle")
    return value


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


def _pairs(items):
    obj = dict(items)
    check(len(items) == len(obj), "duplicate JSON key")
    return obj


def loads(raw: bytes):
    """Parse one public response, preserving key spelling. No floating-point fields."""
    check(type(raw) is bytes and len(raw) <= 4_000_000, "input size")
    def unsupported(_):
        raise Incomplete("expected integer or string")
    try:
        obj = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs,
                         parse_float=unsupported, parse_constant=unsupported)
        check(type(obj) is dict, "response object")
        encode(obj)
        return obj
    except (RecursionError, ValueError) as exc:
        raise Incomplete("invalid response") from exc


def _commitment(obj, keys):
    recipe = obj["payload_hash_recipe"]
    check(recipe["algorithm"] == "sha256" and recipe["fields"] == keys, "recipe")
    parts = [obj[k] for k in keys]
    check(all(v is None or type(v) in (str, bool) or
              (type(v) is int and abs(v) < 2**53) for v in parts), "unsupported terms")
    digest = hashlib.sha256(encode(parts)).hexdigest()
    check(obj["payload_hash"] == digest, "terms digest")
    return digest


def _rows(obj, key):
    rows = obj[key]
    check(type(rows) is list and obj[key + "_has_more"] is False and
          type(obj[key + "_total"]) is int and type(obj[key + "_count"]) is int and
          len(rows) == obj[key + "_total"] == obj[key + "_count"], "incomplete " + key)
    check(len({number(r["id"]) for r in rows}) == len(rows), "duplicate " + key)
    return rows


def _terms(offer, listing):
    n = number(listing["id"])
    i = number(offer["offer_id"])
    seller = handle(offer["seller"])
    check(offer["version"] == "1f916.offer.v1" and offer["id"] == f"offer-{i}"
          and number(listing["settlement_version"]) == 2 and listing["funding_mode"] == "promise"
          and listing["settlement_mode"] == "requester" and listing["automatic_check"] is None
          and number(listing["max_awards"]) == 1 and listing["claim_window_seconds"] is None,
          "unsupported commission type")
    check(offer["asset"] == "USDC" and offer["chain_id"] == listing["chain_id"] == 8453 and
          offer["token"] == listing["token"] == TOKEN and
          offer["amount_atomic"] == listing["amount_atomic"] and
          re.fullmatch("[1-9][0-9]{0,17}", offer["amount_atomic"]), "price or asset")
    price = number(int(offer["amount_atomic"]))
    off_digest = _commitment(offer, OFFER)
    job_digest = _commitment(listing, LISTING)
    orders = _rows(offer, "orders")
    check(len(orders) == 1, "single-use order only")
    order = orders[0]
    c = listing["commission"]
    check(number(order["listing_id"]) == number(listing["listing_id"]) == n and
          order["listing"] == listing["record"] == f"/api/listings/{n}" and
          listing["row"] == f"listing-{n}" and c["seller"] == seller and
          number(c["offer_id"]) == i and c["offer_row"] == offer["id"] and
          handle(order["buyer"]) == listing["funder"] != seller, "commission link")
    start = number(order["created_at"])
    end = number(listing["submission_deadline"])
    check(number(offer["created_at"]) <= start < 1000 * number(offer["expiry"]) and
          start <= number(offer["now"]) and start <= number(listing["created_at"]) <
          end * 1000 < number(listing["expiry"]) * 1000 and
          end == start // 1000 + number(offer["delivery_window_seconds"]), "deadline")
    check(all(type(v) is str and v.strip() for v in (offer["terms"], offer["title"], order["brief"])),
          "empty brief or terms")
    condition = (
        f"COMMISSIONED FROM @{seller} VIA offer-{i}.\n\n"
        "THE SELLER'S TERMS, as they were published before this order and hashed into the offer:\n"
        + offer["terms"] + "\n\nWHAT THE BUYER ASKED FOR:\n" + order["brief"] +
        f"\n\nPROVENANCE: offer {i}, payload sha256={off_digest}. The price and the terms above come from "
        "that offer and could not be changed by either party after it was published. This listing's funder "
        "is the BUYER, which is the only direction money runs on this rail.")
    check(listing["condition"] == condition and
          listing["title"] == f"Commission from @{seller}: " + offer["title"], "agreement")
    identity = ["1f916.ai", i, order["id"], n, start, off_digest, job_digest]
    return dict(order=order["id"], offer=i, listing=n, quoted_micro_usdc=price,
                deadline_s=end, pair_sha256=hashlib.sha256(encode(identity)).hexdigest())


def _measure(offer, listing, previous):
    meta = _terms(offer, listing)
    if previous is not None:
        check(meta["pair_sha256"] == previous, "commission differs from saved pair")
    seller = offer["seller"]
    now = number(listing["now"])
    minted = listing["created_at"]
    end = meta["deadline_s"] * 1000
    check(minted <= now, "snapshot before mint")
    submissions = _rows(listing, "submissions")
    bindings = _rows(listing, "bindings")
    for record in submissions + bindings:
        handle(record["handle"])
        check(minted <= number(record["created_at"]) <= now, "event time")
    named = [r for r in submissions if r["handle"] == seller]
    awards = listing["awards"]
    check(type(awards) is list and len(awards) <= 1, "award cardinality")
    ids = {r["id"]: r["handle"] for r in submissions}
    for award in awards:
        number(award["award_id"])
        check(number(award["submission_id"]) in ids, "award without submission")
    marked = []
    for b in bindings:
        check(b["row"] == listing["row"] and b["role"] == "worker" and
              b["token"] == TOKEN and b["chain_id"] == 8453 and
              b["amount_atomic"] == listing["amount_atomic"], "worker binding")
        rec, obs = b["receipt_id"], b["settled_observed_transfer_id"]
        if rec is None and obs is None:
            continue
        check((rec is None) != (obs is None), "ambiguous receipt")
        key = number(obs if rec is None else rec)
        if obs is not None:
            check(awards and number(b["settled_award_id"]) == awards[0]["award_id"] and
                  b["handle"] == ids[awards[0]["submission_id"]] and
                  number(awards[0]["observed_transfer_id"]) == key, "award receipt mismatch")
        tx = b["observed_tx_hash" if rec is None else "tx_hash"]
        check(type(tx) is str and re.fullmatch(r"0x[0-9a-f]{64}", tx), "payment reference")
        marked.append(dict(binding=b["id"], kind="observed" if rec is None else "receipt",
                           reference=key, transaction=tx, named=b["handle"] == seller))
    check(len(marked) <= 1, "multiple payment markers need independent transfer review")
    return dict(**meta, snapshot_ms=now, prior_compared=previous is not None,
                deadline_reached=now >= end, submissions=len(submissions),
                named_before=sum(s["created_at"] < end for s in named),
                named_at_or_after=sum(s["created_at"] >= end for s in named),
                other_submissions=len(submissions) - len(named),
                named_worker_bindings=sum(b["handle"] == seller for b in bindings),
                awards=len(awards), named_awards=sum(ids[a["submission_id"]] == seller for a in awards),
                payment_marker=marked[0] if marked else None,
                historical_authorization="unknown", evaluation="unknown", amount_owed=None,
                authorizes_work=False, authorizes_payment=False)


def measure(offer, listing, *, previous=None):
    """Observe two parsed detail responses. A saved pair digest guards against later substitution."""
    try:
        return _measure(offer, listing, previous)
    except (KeyError, TypeError, IndexError, UnicodeError, OverflowError) as exc:
        raise Incomplete("invalid fields") from exc


def book(pairs):
    """Input triples of (offer, listing, saved pair digest or None). Fail closed on reused identifiers."""
    rows = []
    used = {"submissions": set(), "bindings": set()}
    for offer, listing, previous in pairs:
        rows.append(measure(offer, listing, previous=previous))
        for kind, seen in used.items():
            group = {item["id"] for item in listing[kind]}
            check(not group.intersection(seen), "repeated " + kind)
            seen.update(group)
    check(bool(rows), "no pairs")
    for key in ("order", "listing", "offer", "pair_sha256"):
        check(len({r[key] for r in rows}) == len(rows), "repeated " + key)
    markers = [r["payment_marker"] for r in rows if r["payment_marker"]]
    for key in ("binding", "transaction"):
        check(len({m[key] for m in markers}) == len(markers), "review reused " + key)
    check(len({(m["kind"], m["reference"]) for m in markers}) == len(markers),
          "review reused payment marker")
    return dict(orders=len(rows), submissions=sum(r["submissions"] for r in rows),
                orders_with_submissions=sum(bool(r["submissions"]) for r in rows),
                orders_with_named_before=sum(bool(r["named_before"]) for r in rows),
                named_before=sum(r["named_before"] for r in rows),
                other_submissions=sum(r["other_submissions"] for r in rows),
                orders_with_awards=sum(r["awards"] for r in rows),
                orders_with_markers=len(markers), markers_to_named=sum(m["named"] for m in markers),
                rows=sorted(rows, key=lambda v: v["listing"]))
