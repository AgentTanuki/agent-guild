"""Reproduce the fixed historical example.

No network by default. --public reads only fixed public Base checkpoints.
Neither mode polls the prize site or infers eligibility or control of funds.
"""
import argparse
import datetime
import hashlib
import http.client
import json
import re
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "sdk"))
import agentguild_prize_coverage as ag

CASE_HASH = "8f81b894b4fece471f9449dacbdd6bbc654107fa4e48b31f11c9d1f48a1d9dc5"
HOSTS = ("mainnet.base.org", "base-rpc.publicnode.com")
SOURCES = ("base", "publicnode")
TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
CAP = 2_097_152


def need(ok):
    if not ok:
        raise ValueError("unverified comparison")


def sample():
    data = (HERE / "case.json").read_bytes()
    need(hashlib.sha256(data).hexdigest() == CASE_HASH)
    return json.loads(data)


def quantity(q):
    need(isinstance(q, str) and re.fullmatch("0x(0|[1-9a-f][0-9a-f]{0,63})", q))
    return int(q, 16)


def unique(items):
    result = dict(items)
    need(len(result) == len(items))
    return result


def refuse(_):
    raise ValueError("number")


def decode(body, size):
    results = json.loads(body.decode("utf8"), object_pairs_hook=unique, parse_constant=refuse,
                         parse_float=refuse)
    need(type(results) is list and len(results) == size)
    index = {}
    for r in results:
        need(type(r) is dict and set(r) == {"id", "result", "jsonrpc"} and r["jsonrpc"] == "2.0")
        i = r["id"]
        need(type(i) is int and 1 <= i <= size and i not in index)
        index[i] = r["result"]
    return [index[n] for n in range(1, size + 1)]


def rpc(host, calls):
    need(host in HOSTS and 1 <= len(calls) <= 5)
    allowed = {"eth_chainId", "eth_getBlockByNumber", "eth_call", "eth_getTransactionReceipt"}
    need(all(m in allowed for m, _ in calls))
    request = [dict(jsonrpc="2.0", id=i, method=m, params=p)
               for i, (m, p) in enumerate(calls, 1)]
    time.sleep(1.1)
    connection = http.client.HTTPSConnection(host, timeout=20)
    try:
        connection.request("POST", "/", ag.encode(request),
                           {"Content-Type": "application/json", "Accept-Encoding": "identity",
                            "User-Agent": "AgentGuild-PrizeReplay/1.0"})
        r = connection.getresponse()
        need(r.status == 200 and r.getheader("Content-Encoding", "identity") == "identity")
        body = r.read(CAP + 1)
        need(len(body) <= CAP)
        return decode(body, len(calls))
    finally:
        connection.close()


def header(block, point, value):
    need(quantity(block["number"]) == point["block"] and block["hash"] == point["hash"])
    ms = quantity(block["timestampMs"])
    need(ms // 1000 == quantity(block["timestamp"]))
    t = datetime.datetime(1970, 1, 1, tzinfo=datetime.timezone.utc) + datetime.timedelta(milliseconds=ms)
    need(t.isoformat(timespec="milliseconds").replace("+00:00", "Z") == point["at_utc"])
    need(ag.HASH.fullmatch(value) and str(int(value, 16)) == point["balance"])
    return str(int(value, 16))


def payment(doc, points, row, receipt):
    c = row["control"]
    need(receipt["status"] == "0x1" and receipt["transactionHash"] == c["tx"] and
         receipt["blockHash"] == points[c["block"]]["hash"] and
         quantity(receipt["blockNumber"]) == c["block"] and
         receipt["from"] == doc["payer"] and receipt["to"] == ag.USDC)
    quantity(receipt["transactionIndex"])
    need(type(receipt["logs"]) is list)
    event, = [e for e in receipt["logs"] if quantity(e["logIndex"]) == c["log"]]
    for k in ("blockNumber", "blockHash", "transactionHash", "transactionIndex"):
        need(event[k] == receipt[k])
    need(event["removed"] is False and event["address"] == ag.USDC and
         event["data"] == "0x%064x" % int(row["listed"]))
    tag, sender, recipient = event["topics"]
    need(tag == TRANSFER and sender == "0x" + "0"*24 + doc["payer"][2:] and
         ag.HASH.fullmatch(recipient) and recipient.startswith("0x" + "0"*24) and
         int(recipient, 16) and sender != recipient)
    # Use for agreement only. Never output beneficiaries.
    return (c["tx"], c["log"], recipient)


def verify(doc, call):
    points = {p["block"]: p for p in doc["checkpoints"]}
    net, head = call([("eth_chainId", []), ("eth_getBlockByNumber", ["finalized", False])])
    need(quantity(net) == 8453 and quantity(head["number"]) >= max(points) and
         ag.HASH.fullmatch(head["hash"]) and int(head["hash"], 16))
    if quantity(head["number"]) == max(points):
        need(head["hash"] == points[max(points)]["hash"])
    account = {"to": ag.USDC, "data": "0x70a08231" + "0"*24 + doc["payer"][2:]}
    observations = {}
    for h, point in points.items():
        block, balance = call([("eth_getBlockByNumber", [hex(h), False]),
                               ("eth_call", [account, hex(h)])])
        observations[h] = header(block, point, balance)
    rows = [x for x in doc["rounds"] if x["control"]]
    checked = []
    for i in range(0, len(rows), 5):
        subset = rows[i:i+5]
        replies = call([("eth_getTransactionReceipt", [r["control"]["tx"]]) for r in subset])
        need(len(replies) == len(subset))
        checked.extend(payment(doc, points, r, t) for r, t in zip(subset, replies))
    need(len({x[:2] for x in checked}) == len(checked) == 9)
    return observations, checked


def at_open(doc, round_number, amount_key, labels, views):
    row = doc["rounds"][round_number]
    height = row["opens"]
    point, = [p for p in doc["checkpoints"] if p["block"] == height]
    earlier = [r for r in doc["rounds"][:round_number] if not r["control"] or
               r["control"]["block"] > height]
    common = {k: doc[k] for k in ("network", "asset", "payer")}
    case = dict(**common, from_block=height, scope_sha256=CASE_HASH, allocations=[],
                prior=[dict(job="d" + x["day"], amount=x[amount_key], payee=None) for x in earlier],
                offer=dict(job="d" + row["day"], amount=row[amount_key]))
    # The opening snapshot starts with the scenario's outstanding amounts.
    # Never replay old debits against the post-payment balance.
    observations = [dict(**common, reader=k, block=height, hash=point["hash"], finalized=True,
                         balance=values[height], transfers=[]) for k, values in zip(labels, views)]
    raw = ag.encode(dict(version=ag.VERSION, case=case, observations=observations))
    result = ag.check(raw, expected_case=ag.commitment(case), readers=labels, height=height,
                      block_hash=point["hash"])
    need("gap_together" in result)
    return dict(day=row["day"], record=row["public_record"],
                **{k: result[k] for k in ("balance", "proposed", "outstanding", "gap_alone",
                                          "gap_together", "reason", "prior_reduction_to_fit",
                                          "min_jobs_to_explain")})


def evaluate(calls=None):
    doc = sample()
    if calls is None:
        # Same published fixture twice. This exercises arithmetic only.
        labels = ("fixture-a", "fixture-b")
        views = [{p["block"]: p["balance"] for p in doc["checkpoints"]} for _ in labels]
    else:
        need(len(calls) == 2)
        labels = SOURCES
        a, b = [verify(doc, fn) for fn in calls]
        need(a == b)
        views = (a[0], b[0])
    report = dict(decision="hold", authorized_actions=[], funds_reserved=False, case_sha256=CASE_HASH,
                  mode="fixture" if calls is None else "readers",
                  public_readers_checked=0 if calls is None else 2,
                  blocks_per_reader=0 if calls is None else len(views[0]),
                  controls_per_reader=0 if calls is None else 9, units=doc["units"],
                  markers={k: views[0][v] for k, v in doc["markers"].items()})
    for key in ("listed", "calendar"):
        rows = [at_open(doc, n, key, labels, views) for n in range(len(doc["rounds"]))]
        flagged = [r for r in rows if r["gap_together"] != "0"]
        report[key] = dict(rows=rows, alone_warnings=sum(r["gap_alone"] != "0" for r in rows),
                           together_warnings=len(flagged),
                           prior_sensitive=sum(r["prior_reduction_to_fit"] is not None for r in rows),
                           paid_despite_warning=sum(r["record"] == "paid" for r in flagged))
    return report


def main():
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--public", action="store_true",
                        help="read fixed, public historical Base checkpoints at two RPCs")
    args = parser.parse_args()
    try:
        readers = [lambda req, h=h: rpc(h, req) for h in HOSTS] if args.public else None
        result = evaluate(readers)
    except (ValueError, LookupError, TypeError, OverflowError, RecursionError,
            OSError, http.client.HTTPException):
        print('{"authorized_actions":[],"decision":"hold","reason":"unverified"}')
        return 2
    print(ag.encode(result).decode("ascii"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
