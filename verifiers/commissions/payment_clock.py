"""Replay the published records of a single-route 1F916 award.

Trust inputs acquired separately. Times describe different systems. A later
registry entry never authorizes sending money again. No HTTP or wallet code.
"""
import hashlib
from pathlib import Path
import re
import sys

from check_book import read

from agentguild_commissions import (  # imported via check_book's SDK path
    Incomplete, LISTING, TOKEN, _commitment, _rows, check, encode, handle, number,
)

RECEIPT = ("version binding_payload_hash submitter_id docket_id amount_atomic chain_id token "
           "address tx_hash transfer_log_index source_address transaction_sender block_number "
           "block_hash block_timestamp finalized_block_number confirmations_at_recording "
           "funding_relationship funder_address funder_statement funder_signature "
           "funder_attestation_hash checked_at created_at").split()
TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
HERE = Path(__file__).resolve().parent


def _hash(value):
    check(type(value) is str and re.fullmatch("[0-9a-f]{64}", value), "sha256")
    return value


def _hex(value, width):
    check(type(value) is str and re.fullmatch(r"0x[0-9a-f]{" + str(width) + "}", value)
          and int(value, 16) > 0, "nonzero hex")
    return value


def _quantity(value):
    check(type(value) is str and re.fullmatch("0x(?:0|[1-9a-f][0-9a-f]{0,63})", value),
          "RPC quantity")
    return int(value, 16)


def _same(a, b):
    return encode(a) == encode(b)


def _one(rows):
    found = list(rows)
    check(len(found) == 1, "missing or ambiguous link")
    return found[0]


def _listing(listing, pin):
    i = number(listing["id"])
    check(number(listing["listing_id"]) == i and listing["row"] == f"listing-{i}" and
          listing["record"] == f"/api/listings/{i}" and number(listing["settlement_version"]) == 2
          and number(listing["max_awards"]) == 1 and listing["settlement_mode"] == "requester"
          and listing["funding_mode"] == "promise" and listing["automatic_check"] is None and
          listing["award_on_timeout"] is False and listing["mod_state"] is None, "unsupported job")
    check(_commitment(listing, LISTING) == _hash(pin), "wrong job terms")
    check(listing["token"] == TOKEN and number(listing["chain_id"]) == 8453 and
          type(listing["amount_atomic"]) is str and
          re.fullmatch("[1-9][0-9]{0,15}", listing["amount_atomic"]), "Base USDC only")
    number(int(listing["amount_atomic"]))
    check(type(listing["awards"]) is list, "award array")
    award = _one(listing["awards"])
    check(award["amount_atomic"] == listing["amount_atomic"] and
          award["awarded_by"] == "requester" and award["verdict_id"] is None and
          award["state"] == "paid" and award["settled_by"] == "receipt"
          and award["observed_transfer_id"] is None and award["settlement_block"] is None,
          "recorded worker receipt required")
    j, sid = number(award["award_id"]), number(award["submission_id"])
    subs = _rows(listing, "submissions")
    sub = _one(s for s in subs if s["id"] == sid)
    check(number(sub["award_id"]) == j and sub["economic_state"] == "paid" and
          _one(s["id"] for s in subs if s["award_id"] == j) == sid, "award and submission")
    rows = _rows(listing, "bindings")
    worker = handle(sub["handle"])
    route = _one(b for b in rows if b["role"] == "worker" and b["handle"] == worker)
    rid = number(award["receipt_id"])
    check(number(route["receipt_id"]) == rid and route["settled_observed_transfer_id"] is None
          and _one(b["id"] for b in rows if b["receipt_id"] == rid) == route["id"], "receipt")
    return award, sub, route


def _linked(listing, route, binding):
    i = number(binding["id"])
    check(number(route["id"]) == i and route["record"] == f"/api/payout-bindings/{i}"
          and binding["anchor_kind"] == "listing" and binding["anchor_role"] == "worker"
          and binding["settled_by"] == "receipt" and binding["observed_transfer_id"] is None,
          "binding selection")
    for anchor in (binding["anchor_at_binding"], binding["anchor_current"]):
        check(anchor["id"] == listing["row"] and number(anchor["listing_id"]) == listing["id"] and
              anchor["payload_hash"] == listing["payload_hash"], "binding anchor")
    p = binding["payload"]
    check(all(_same(binding[k], p[k]) for k in binding.keys() & p.keys())
          and all(k in binding for k in ("handle", "address", "row", "amount_atomic",
              "token", "chain_id", "expiry", "created_at", "authorization_verified_at"))
          and all(_same(route[k], p[k]) for k in ("row", "handle", "created_at", "expiry",
              "amount_atomic", "token", "chain_id", "authorization_verified_at", "authorization_verification"))
          and all(_same(p[k], listing[k]) for k in ("row", "token", "chain_id", "amount_atomic"))
          and p["address"] == _hex(route["payout_address"], 40)
          and p["authorization_verification"] == "valid-at-binding-event", "worker or price")
    preimage = ":".join(str(p[k]) for k in ("version", "handle", "row", "amount_atomic",
                                           "chain_id", "token", "address", "expiry"))
    check(p["version"] == "1f916.payout.v1" and p["preimage"] == preimage and
          p["authorization_hash"] == hashlib.sha256(preimage.encode()).hexdigest(), "route preimage")
    r = binding["receipt"]
    check(number(r["id"]) == number(binding["receipt_id"]) == route["receipt_id"], "receipt id")
    t = r["payload"]
    check(set(t) == set(RECEIPT) and all(_same(r[k], t[k]) for k in r.keys() & t.keys()) and
          all(k in r for k in ("tx_hash", "transfer_log_index", "block_number", "block_hash",
                               "source_address", "block_timestamp", "created_at")), "receipt fields")
    check(r["payload_hash_recipe"]["fields"] == RECEIPT and
          r["payload_hash_recipe"]["algorithm"] == "sha256" and
          _hash(r["payload_hash"]) == hashlib.sha256(encode([t[k] for k in RECEIPT])).hexdigest(),
          "receipt digest")
    check(t["version"] == p["version"] and t["binding_payload_hash"] == _hash(binding["payload_hash"])
          and t["docket_id"] == listing["row"] and
          all(_same(t[k], p[k]) for k in ("token", "chain_id", "amount_atomic", "address")) and
          t["tx_hash"] == _hex(route["tx_hash"], 64) and
          _hex(t["source_address"], 40) == route["receipt_source"] == t["funder_address"] != t["address"]
          and type(t["transfer_log_index"]) is int and 0 <= t["transfer_log_index"] < 2**53 and
          number(t["finalized_block_number"]) >= number(t["block_number"]), "payment record")
    _hex(t["block_hash"], 64)
    _hex(t["transaction_sender"], 40)
    return t


def _chain(obs, t):
    """Compare saved RPC results. The caller supplies source identity and transport trust."""
    h, f, r = obs["block"], obs["finalized"], obs["receipt"]
    check(obs["chain"] == "0x2105" and _quantity(f["number"]) > t["block_number"] and
          _quantity(h["number"]) == t["block_number"] == _quantity(r["blockNumber"]) and
          _quantity(h["timestamp"]) == t["block_timestamp"] < _quantity(f["timestamp"]) and
          h["hash"] == r["blockHash"] == t["block_hash"] and r["status"] == "0x1" and
          r["transactionHash"] == t["tx_hash"] and r["from"] == t["transaction_sender"], "RPC envelope")
    _hex(f["hash"], 64)
    _quantity(r["transactionIndex"])
    check(type(r["logs"]) is list and 0 < len(r["logs"]) <= 10000, "logs")
    event = _one(e for e in r["logs"] if _quantity(e["logIndex"]) == t["transfer_log_index"])
    check(event["removed"] is False and event["address"].lower() == TOKEN and
          all(event[k] == r[k] for k in ("blockHash", "blockNumber", "transactionHash", "transactionIndex"))
          and event["data"] == "0x" + format(int(t["amount_atomic"]), "064x")
          and event["topics"] == [TRANSFER, "0x" + t["source_address"][2:].zfill(64),
                                  "0x" + t["address"][2:].zfill(64)], "transfer event")


def trace(listing, binding, pin, *, observations=None):
    """Read settled, single-award history. No instructions to pay, refund or retry."""
    try:
        award, sub, route = _listing(listing, pin)
        t = _linked(listing, route, binding)
        source = listing["funder_address"]
        if source is not None:
            _hex(source, 40)
        named = source == t["source_address"]
        check(sub["paid"] is named and sub["paid_by_third_party"] is (not named) and
              listing["state"] == ("paid" if named else "paid-by-third-party"), "payer category")
        block_ms = 1000 * number(t["block_timestamp"])
        paid = number(award["paid_at"])
        decided, ready = number(award["awarded_at"]), number(award["ready_at"])
        routed = number(route["created_at"])
        check(number(listing["created_at"]) <= number(sub["created_at"]) <= decided
              == number(award["payable_at"]) <= ready <= block_ms < 1000 * number(route["expiry"])
              and routed <= number(route["authorization_verified_at"]) <= ready
              and block_ms <= number(t["checked_at"]) <= number(t["created_at"]) == paid
              <= min(number(listing["now"]), number(binding["now"]))
              and award["ready_payout_address"] == t["address"], "unsupported clock order")
        if observations is not None:
            check(type(observations) is dict and len(observations) == 2 and
                  all(type(k) is str and re.fullmatch("[a-z0-9_-]{1,48}", k) for k in observations),
                  "two source labels required")
            for obs in observations.values():
                _chain(obs, t)
        return dict(listing=listing["id"], terms_sha256=pin, award=award["award_id"],
                    submission=sub["id"], binding=route["id"], receipt=award["receipt_id"],
                    amount_micro_usdc=int(t["amount_atomic"]), listing_wallet_matches=named,
                    submitted_ms=sub["created_at"], awarded_ms=decided, route_ms=routed,
                    route_after_award=routed > decided, ready_ms=ready, transfer_block_s=t["block_timestamp"],
                    receipt_ms=paid, block_to_record_ms=paid - block_ms,
                    block=t["block_number"], block_hash=t["block_hash"], tx=t["tx_hash"],
                    log_index=t["transfer_log_index"], checked_rpc_inputs=2 if observations else 0,
                    replay_authorized=False)
    except (AttributeError, KeyError, ValueError, TypeError, RecursionError, OverflowError) as exc:
        raise Incomplete("missing, inconsistent or unsupported payment history") from exc


def compare(folder, sample, with_chain=False):
    rows = []
    check(len(sample["cases"]) == 4, "reference set")
    for case in sample["cases"]:
        gold = case["history"]
        i, j = number(gold["listing"]), number(gold["binding"])
        pair = read(folder / f"rpc-{i}.json") if with_chain else None
        row = trace(read(folder / f"listing-{i}.json"), read(folder / f"binding-{j}.json"),
                    gold["terms_sha256"], observations=pair)
        check(row == dict(gold, checked_rpc_inputs=2 if with_chain else 0), "reference changed")
        rows.append(row)
    check(len({row["listing"] for row in rows}) == len({(row["tx"], row["log_index"])
          for row in rows}) == len(rows), "reused listing or transfer")
    return rows


if __name__ == "__main__":
    if len(sys.argv) not in (2, 3) or len(sys.argv) == 3 and sys.argv[2] != "--with-chain":
        raise SystemExit("usage: python payment_clock.py DIRECTORY [--with-chain]")
    try:
        rows = compare(Path(sys.argv[1]), read(HERE / "clocks.json"), len(sys.argv) == 3)
        print(encode({"matched": len(rows), "rows": rows}).decode())
    except (Incomplete, KeyError, TypeError, OSError, ValueError):
        print('{"result":"incomplete_or_changed","replay_authorized":false}')
        raise SystemExit(2)
