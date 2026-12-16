"""Local, read-only Base bounty comparison. No remote requests, payment or retries.

The caller supplies two independently collected views and a separately pinned
scope. Agreement is conditional on those inputs. A matching event is not an
attestation of solvency, authorship, independent RPC sources or cash received.
"""
from hashlib import sha256
import json
import re

from eth_abi import decode, encode
from eth_abi.exceptions import DecodingError
from eth_utils import is_checksum_address, keccak


ESCROW = "0xa741eff41bcf14793e61cebb4179e05c9124d3f6"
MAX_BYTES = 2_000_000
MAX_ROWS = 128
BOUNTY = ("(address,string,uint64,uint8,uint128,uint64,uint64,uint8,address,"
          "uint64,address,uint128,uint128,uint64,(uint256,uint256,uint256,uint256))")
ROWS = "(address,string,address,bytes32,uint8,uint8,uint8,uint64,uint64,uint96,uint64,address)[]"
STATES = ("Prepared", "PendingVerdikta", "Failed", "PassedPaid", "PassedUnpaid",
          "PendingCreatorApproval")
EMPTY = dict(decision="hold", authorizes_payment=False, settlement_confirmed=False)


class Hold(ValueError):
    pass


def check(ok, reason="invalid_input"):
    if not ok:
        raise Hold(reason)


def unique(pairs):
    result = dict(pairs)
    check(len(result) == len(pairs), "duplicate_key")
    return result


def reject(_):
    raise Hold("integer_required")


def canon(obj):
    return json.dumps(obj, separators=(",", ":"), sort_keys=True,
                      ensure_ascii=True, allow_nan=False).encode("ascii")


def digest(obj):
    return sha256(canon(obj)).hexdigest()


def fields(obj, keys):
    check(type(obj) is dict and set(obj) == set(keys.split()))


def natural(value, maximum=2**64 - 1):
    check(type(value) is int and 0 <= value <= maximum)
    return value


def quantity(value):
    check(isinstance(value, str) and re.fullmatch("0x(0|[1-9a-f][0-9a-f]{0,15})", value))
    return int(value, 16)


def binary(s, n=None):
    check(type(s) is str and len(s) <= 500_002 and re.fullmatch("0x(?:[a-f0-9]{2})*", s))
    check(n is None or len(s) == 2*n + 2)
    return bytes.fromhex(s[2:])


def identifier(s, n=32):
    check(any(binary(s, n)))
    return s


def addr(s):
    check(type(s) is str and s.startswith("0x") and (s == s.lower() or is_checksum_address(s)),
          "address_encoding")
    return identifier(s.lower(), 20)


def unpack(types, data):
    buf = binary(data)
    # Check the outer count before asking the ABI decoder to build a dynamic array.
    if types == [ROWS]:
        check(len(buf) >= 64 and int.from_bytes(buf[:32], "big") == 32 and
              0 < int.from_bytes(buf[32:64], "big") <= MAX_ROWS, "row_limit")
    values = decode(types, buf)
    check(encode(types, values) == buf, "noncanonical_abi")
    return values


def topic(sig):
    return "0x" + keccak(text=sig).hex()


def logs_bloom(logs):
    """Recompute the receipt's 2048-bit filter. It excludes indices and amounts."""
    bits = 0
    for event in logs:
        for member in (event["address"], *event["topics"]):
            prefix = keccak(binary(member))[:6]
            for pos in (0, 2, 4):
                bits |= 1 << (int.from_bytes(prefix[pos:pos+2], "big") & 2047)
    return f"0x{bits:0512x}"


FINAL = topic("SubmissionFinalized(uint256,uint256,bool,bool,uint256,uint256,string)")
CREATOR = topic("CreatorApproved(uint256,uint256,address,uint256)")
PAYOUT = topic("PayoutSent(uint256,address,uint256)")
DEFER = topic("PaymentDeferred(address,uint256)")
REFUND = topic("EthRefunded(uint256,uint256,uint256)")


def normalize_scope(scope, expected):
    fields(scope, "chain escrow job tx winner amount_wei before_utc")
    check(scope["chain"] == 8453 and scope["escrow"] == ESCROW and
          natural(scope["before_utc"]) > 0, "scope")
    natural(scope["job"])
    identifier(scope["tx"])
    identifier(scope["winner"], 20)
    value = scope["amount_wei"]
    check(type(value) is str and re.fullmatch("[1-9][0-9]{0,38}", value)
          and int(value) < 2**128, "amount")
    check(digest(scope) == expected, "scope_changed")


def header(h):
    fields(h, "number hash timestamp")
    check(quantity(h["number"]) > 0 and quantity(h["timestamp"]) > 0)
    identifier(h["hash"])
    return h


def view(raw, scope, height, name, shape):
    fields(raw, "method params result")
    call = topic(name + "(uint256)")[:10] + f'{scope["job"]:064x}'
    check(raw["method"] == "eth_call" and
          raw["params"] == [{"to": ESCROW, "data": call}, height], "wrong_snapshot_call")
    return unpack([shape], raw["result"])[0]


def evidence(obs, s):
    fields(obs, "reader chainId block snapshot receipt bounty submissions")
    check(type(obs["reader"]) is str and re.fullmatch("[a-z0-9_-]{1,32}", obs["reader"]))
    check(quantity(obs["chainId"]) == s["chain"], "chain")
    h, last = header(obs["block"]), header(obs["snapshot"])
    check(quantity(last["number"]) >= quantity(h["number"]) and
          quantity(last["timestamp"]) >= quantity(h["timestamp"]) and
          (h == last or (h["number"] != last["number"] and h["hash"] != last["hash"])),
          "snapshot_order")
    receipt = obs["receipt"]
    fields(receipt, "blockHash blockNumber transactionHash transactionIndex status logs logsBloom")
    check(receipt["status"] == "0x1" and receipt["blockHash"] == h["hash"] and
          receipt["blockNumber"] == h["number"] and receipt["transactionHash"] == s["tx"],
          "wrong_receipt")
    tx_index = quantity(receipt["transactionIndex"])
    logs = receipt["logs"]
    check(type(logs) is list and 2 <= len(logs) <= 64, "receipt_shape")
    indices = []
    for log in logs:
        fields(log, "removed logIndex address topics data transactionHash transactionIndex blockHash blockNumber")
        check(log["removed"] is False and
              all(log[k] == receipt[k] for k in
                  ("transactionHash", "transactionIndex", "blockHash", "blockNumber")), "log_identity")
        indices.append(quantity(log["logIndex"]))
        identifier(log["address"], 20)
        keys = log["topics"]
        check(type(keys) is list and len(keys) <= 4)
        for key in keys:
            binary(key, 32)
        binary(log["data"])
    check(indices == list(range(indices[0], indices[0]+len(logs))), "log_order")
    check(receipt["logsBloom"] == logs_bloom(logs), "inconsistent_receipt_filter")
    own = [e for e in logs if e["address"] == ESCROW]
    check(all(e["topics"] for e in own), "unknown_event")
    names = [e["topics"][0] for e in own]
    check(DEFER not in names, "deferred_credit_possible")
    check(len(names) in (2, 3) and names[0] in (FINAL, CREATOR) and names[1] == PAYOUT
          and names[2:] in ([], [REFUND]), "unsupported_sequence")
    a, b = own[:2]
    check(quantity(b["logIndex"]) == quantity(a["logIndex"]) + 1, "nonadjacent_pair")
    job_word = "0x" + encode(["uint256"], [s["job"]]).hex()
    winner_word = "0x" + encode(["address"], [s["winner"]]).hex()
    check(b["topics"] == [PAYOUT, job_word, winner_word] and a["topics"][1:2] == [job_word],
          "wrong_award")
    amount, = unpack(["uint256"], b["data"])
    check(amount == int(s["amount_wei"]), "amount")
    check(len(a["topics"]) == (3 if names[0] == FINAL else 4), "wrong_selection")
    selected = int(a["topics"][2], 16)
    current = view(obs["bounty"], s, last["number"], "getBounty", BOUNTY)
    table = view(obs["submissions"], s, last["number"], "getSubmissions", ROWS)
    check(current[7] == 1 and current[4] == 0 and current[8] == s["winner"] and
          current[9] == len(table) and selected < len(table), "award_state")
    check(all(entry[4] < len(STATES) for entry in table) and
          [i for i, entry in enumerate(table) if STATES[entry[4]] == "PassedPaid"] == [selected],
          "selected_status")
    item = table[selected]
    settled = quantity(h["timestamp"])
    check(item[0] == s["winner"] and item[8] == settled and
          0 < current[5] <= item[7] <= settled, "winner_state")
    if names[0] == FINAL:
        passed, paid, yes, no, _ = unpack(["bool", "bool", "uint256", "uint256", "string"], a["data"])
        check(passed and paid and yes >= current[3] and (yes, no) == item[5:7] and
              current[12] == amount, "finalization")
        route = "jury"
    else:
        check(a["topics"][3] == winner_word and unpack(["uint256"], a["data"]) == (amount,)
              and current[11] == amount, "creator_approval")
        route = "creator"
    refund = None
    if len(own) == 3:
        check(own[2]["topics"] == [REFUND, job_word, a["topics"][2]], "unrelated_refund")
        refund = str(unpack(["uint256"], own[2]["data"])[0])
    summary = dict(submission_id=selected, route=route, event_utc=settled, tx_index=tx_index,
                   selection_log=quantity(a["logIndex"]), payout_log=quantity(b["logIndex"]),
                   before_cutoff=settled < s["before_utc"], separate_refund_wei=refund,
                   award_wei=str(amount))
    return summary, table


def compare(board, s, summary, table):
    fields(board, "jobId contractAddress status awardTxHash winner settledAt submissionCount submissions")
    check(natural(board["jobId"]) == s["job"] and board["contractAddress"] == ESCROW and
          board["status"] == "AWARDED" and board["winner"] == s["winner"] and
          board["awardTxHash"] == s["tx"], "board_identity")
    rows = board["submissions"]
    check(type(rows) is list and len(rows) == natural(board["submissionCount"], MAX_ROWS),
          "listing_count")
    seen, claimed, unmarked, shifted, across = set(), [], [], [], []
    for r in rows:
        fields(r, "submissionId hunter onChainStatus paidWinner finalizedAt")
        i = natural(r["submissionId"])
        check(i < len(table) and i not in seen, "invalid_or_duplicate_id")
        seen.add(i)
        raw = table[i]
        check(identifier(r["hunter"], 20) == raw[0] and r["onChainStatus"] == STATES[raw[4]],
              "row_conflict")
        mark = r["paidWinner"]
        check(mark is None or type(mark) is bool)
        if mark is True:
            claimed.append(i)
        if mark is None:
            unmarked.append(i)
        t = r["finalizedAt"]
        if t is None:
            check(raw[8] == 0, "unreported_time")
        else:
            check(natural(t) > 0 and raw[8] > 0, "unexpected_time")
            if t != raw[8]:
                shifted.append(i)
            if (t < s["before_utc"]) != (raw[8] < s["before_utc"]):
                across.append(i)
    board_time = natural(board["settledAt"])
    check(board_time > 0)
    return dict(listed=len(rows), on_chain=len(table), missing_ids=sorted(set(range(len(table))) - seen),
                all_ids_present=len(seen) == len(table),
                flagged=sorted(claimed), unknown_flags=sorted(unmarked),
                positive_flags_match_selection=claimed == [summary["submission_id"]],
                shifted_final_times=sorted(shifted), final_times_across_cutoff=sorted(across),
                board_utc=board_time, board_before_cutoff=board_time < s["before_utc"],
                difference_seconds=board_time-summary["event_utc"])


def project(doc):
    """Reduce public result objects locally. Do not follow any links in the responses."""
    fields(doc, "scope board views")
    check(doc["board"]["success"] is True and doc["board"]["job"]["onChain"] is True,
          "board_not_linked")
    j = doc["board"]["job"]

    def pick(d, names):
        check(type(d) is dict)
        return {k: d[k] for k in names.split()}

    board = pick(j, "jobId status awardTxHash settledAt submissionCount")
    check(type(j["submissions"]) is list and len(j["submissions"]) <= MAX_ROWS, "row_limit")
    board.update(winner=addr(j["winner"]), contractAddress=addr(j["contractAddress"]), submissions=[])
    for line in j["submissions"]:
        item = pick(line, "submissionId onChainStatus")
        item.update(hunter=addr(line["hunter"]), paidWinner=line.get("paidWinner"),
                    finalizedAt=line.get("finalizedAt"))
        board["submissions"].append(item)
    check(type(doc["views"]) is list and len(doc["views"]) == 2, "two_readers_required")
    views = []
    for source in doc["views"]:
        fields(source, "reader chainId block snapshot receipt bounty submissions")
        row = pick(source, "reader chainId bounty submissions")
        for k in ("block", "snapshot"):
            row[k] = pick(source[k], "number hash timestamp")
        receipt = pick(source["receipt"], "blockHash blockNumber transactionHash transactionIndex status logsBloom")
        logs = source["receipt"]["logs"]
        check(type(logs) is list and 2 <= len(logs) <= 64, "receipt_shape")
        receipt["logs"] = []
        for entry in logs:
            value = pick(entry, "removed logIndex address topics data transactionHash transactionIndex blockHash blockNumber")
            if "blockTimestamp" in entry:
                check(entry["blockTimestamp"] == row["block"]["timestamp"], "log_timestamp")
            if "blockTimestampMs" in entry:
                check(quantity(entry["blockTimestampMs"]) // 1000 == quantity(row["block"]["timestamp"]),
                      "log_timestamp")
            receipt["logs"].append(value)
        row["receipt"] = receipt
        views.append(row)
    return dict(scope=doc["scope"], board=board, views=views)


def review(raw, expected, *, saved=False):
    """Return observations about one pinned scope. Never turn a discrepancy into authority."""
    base = dict(EMPTY, authorized_actions=[])
    try:
        check(type(raw) is bytes and 0 < len(raw) <= MAX_BYTES, "size")
        check(type(saved) is bool)
        # A discarded display field may be a decimal. No decimal may reach an evidence field.
        parse_amount = (lambda _: object()) if saved else reject
        doc = json.loads(raw.decode("utf-8"), object_pairs_hook=unique, parse_float=parse_amount,
                         parse_constant=reject)
        if saved:
            doc = json.loads(canon(project(doc)))
        fields(doc, "scope board views")
        scope = doc["scope"]
        normalize_scope(scope, expected)
        views = doc["views"]
        check(type(views) is list and len(views) == 2, "two_readers_required")
        first, table = evidence(views[0], scope)
        second, _ = evidence(views[1], scope)
        check(views[0]["reader"] != views[1]["reader"], "same_reader")

        def payload(v):
            return digest({k: x for k, x in v.items() if k != "reader"})

        check(first == second and payload(views[0]) == payload(views[1]), "reader_disagreement")
        board = compare(doc["board"], scope, first, table)
        return dict(base, outcome="selection_observed", selection=first, listing=board,
                    scope_sha256=expected, receipt_sha256=digest(views[0]["receipt"]))
    except Hold as error:
        return dict(base, outcome="unresolved", reason=str(error))
    except (ValueError, OverflowError, UnicodeError, TypeError, KeyError, IndexError, RecursionError,
            DecodingError):
        return dict(base, outcome="unresolved", reason="malformed_evidence")
