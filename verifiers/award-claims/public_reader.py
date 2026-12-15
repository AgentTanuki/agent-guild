"""Optional bounded public observation. No accounts, transaction methods or wallet filter.

Performs fixed HTTPS reads only when explicitly requested. Never retry a failure.
The two RPCs are public, rate limited and may share infrastructure. For low volume
research only. Keep the accompanying SDK file and import it from the same revision.
"""
import http.client
import json
from pathlib import Path
import re
import sys
import time
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sdk"))
from agentguild_awards import (CHAIN, HUB, PROVIDERS, MAX_JOBS, Hold, compare, config, decode_job,
                               digest, header, need, quantity, uint, word)

INDEX = ("https://api.goldsky.com/api/public/project_cmtu7wslg04s501ovc2je3beh/"
         "subgraphs/elgora-elgorahub-base/production/gn")
QUERY = ("{ _meta { block { number } hasIndexingErrors } claims(first:100) "
         "{ bountyId claimant claimedTxHash claimedBlockNumber } }")
SELECTOR = {
    "ESCROW_TOKEN": "0xaea3c667", "ESCROW_TOKEN_DECIMALS": "0xde5ed2c7",
    "BPS_DENOMINATOR": "0xe1a45218", "bountyCount": "0x3e362c96",
    "payoutScheme": "0x9508ebb5", "paused": "0x5c975abb",
    "getBounty": "0xee8c4bbf", "winnerPoolClaimed": "0xee54657b",
}
GETTERS = tuple(SELECTOR)[:6]
MAX_BYTES = 2_000_000


def _unique(keys):
    obj = dict(keys)
    need(len(obj) == len(keys), "duplicate_key")
    return obj


def _invalid(_):
    raise Hold("invalid_number")


def _post(url, request):
    need(url in (*PROVIDERS, INDEX), "outside_scope")
    u = urlsplit(url)
    conn = http.client.HTTPSConnection(u.hostname, timeout=22)
    try:
        conn.request("POST", u.path or "/", json.dumps(request).encode("ascii"), headers={
            "Content-Type": "application/json", "Accept": "application/json",
            "Accept-Encoding": "identity", "User-Agent": "AgentGuild-Award-Research/1.0"})
        r = conn.getresponse()
        need(r.status == 200 and (r.getheader("Content-Encoding") or "identity") == "identity",
             "reader_unavailable")
        raw = r.read(MAX_BYTES+1)
        need(0 < len(raw) <= MAX_BYTES, "body_limit")
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique,
                          parse_constant=_invalid, parse_float=_invalid)
    finally:
        conn.close()


def _call(name, height, job_id=None):
    need(quantity(height) > 0 and name in SELECTOR)
    if name in GETTERS:
        need(job_id is None)
        suffix = ""
    else:
        suffix = word(uint(job_id, MAX_JOBS-1))[2:]
    return "eth_call", [dict(to=HUB, data=SELECTOR[name]+suffix), height]


def _allow(method, params):
    if method == "eth_chainId":
        return params == []
    if method == "eth_getBlockByNumber":
        return len(params) == 2 and params[1] is False and (
            params[0] == "finalized" or quantity(params[0]) > 0)
    if method == "eth_getTransactionReceipt":
        return len(params) == 1 and bool(digest(params[0]))
    if method != "eth_call" or len(params) != 2:
        return False
    payload = params[0]["data"]
    for name, selector in SELECTOR.items():
        if payload.startswith(selector):
            i = None if name in GETTERS else int(payload[10:], 16)
            return (method, params) == _call(name, params[1], i)
    return False


class Reader:
    def __init__(self, url):
        need(url in PROVIDERS)
        self.url = url
        self.interval = 1.7 if url == PROVIDERS[0] else 4.5
        self.size = 4 if url == PROVIDERS[0] else 2
        self.next = 0
        self.deadline = time.monotonic()+660
        self.calls = 0

    def batch(self, calls):
        need(self.calls + len(calls) <= 144 and all(_allow(*a) for a in calls), "read_budget")
        out = []
        for i in range(0, len(calls), self.size):
            piece = calls[i:i+self.size]
            req = [dict(jsonrpc="2.0", method=m, params=params, id=n)
                   for n, (m, params) in enumerate(piece, 1)]
            delay = self.next-time.monotonic()
            if delay > 0:
                time.sleep(delay)
            need(time.monotonic() < self.deadline, "timeout")
            self.calls += len(req)
            reply = _post(self.url, req)
            self.next = time.monotonic()+self.interval
            need(type(reply) is list and len(reply) == len(req), "batch_size")
            slots = {}
            for answer in reply:
                n = uint(answer["id"], len(req))
                need(n and n not in slots and answer["jsonrpc"] == "2.0" and "error" not in answer
                     and answer["result"] is not None, "rpc_response")
                slots[n] = answer["result"]
            out.extend(slots[r["id"]] for r in req)
        return out


def _head(b):
    return dict(header({k: b[k] for k in ("number", "hash", "timestamp")}))


def _block(height):
    return "eth_getBlockByNumber", [height, False]


def _views(reader, final, height):
    observed, *replies = reader.batch([_block(height)] + [_call(k, height) for k in GETTERS])
    h = _head(observed)
    need(h["number"] == height and quantity(height) <= quantity(final), "bad_height")
    settings = dict(zip(GETTERS, replies, strict=True))
    total = config(settings)
    raw = reader.batch([_call("getBounty", height, i) for i in range(total)])
    jobs = [dict(id=i, bounty=x, claimed=None, payment=None) for i, x in enumerate(raw)]
    winners = [i for i, x in enumerate(raw) if decode_job(x, quantity(h["timestamp"]))["status"] == 1]
    states = reader.batch([_call("winnerPoolClaimed", height, i) for i in winners])
    for i, state in zip(winners, states, strict=True):
        jobs[i]["claimed"] = state
    return dict(provider=reader.url, chain=hex(CHAIN), finalized=final, head=h, config=settings, jobs=jobs)


def _decimal(v):
    need(type(v) is str and re.fullmatch("0|[1-9][0-9]{0,15}", v), "index_value")
    return uint(int(v))


def _discovery(snap):
    # Public index supplies only candidate transaction hashes. Receipt data and
    # block inclusion are still required from both RPCs. No wallet is queried.
    r = _post(INDEX, {"query": QUERY})
    need(not r.get("errors"), "index_error")
    obj = r["data"]
    meta = obj["_meta"]
    height = quantity(snap["head"]["number"])
    rows = obj["claims"]
    need(meta["hasIndexingErrors"] is False and uint(meta["block"]["number"]) >= height
         and type(rows) is list and len(rows) < 100, "partial_index")
    candidates = {}
    for rec in rows:
        if _decimal(rec["claimedBlockNumber"]) > height:
            continue
        i = _decimal(rec["bountyId"])
        need(i < len(snap["jobs"]), "index_id")
        job = snap["jobs"][i]
        if job["claimed"] is None:
            continue
        t = decode_job(job["bounty"], quantity(snap["head"]["timestamp"]))
        if rec["claimant"] != t["winner"]:
            continue
        need(i not in candidates and job["claimed"] == word(t["net"]), "index_counter_conflict")
        candidates[i] = digest(rec["claimedTxHash"])
    need(len(candidates) == len(set(candidates.values())), "reused_index_hash")
    return candidates


def _receipts(reader, snap, candidates):
    hashes = list(candidates.values())
    records = reader.batch([("eth_getTransactionReceipt", [tx]) for tx in hashes])
    for r, expected in zip(records, hashes, strict=True):
        need(r["transactionHash"] == expected and r["to"] == HUB and r["status"] == "0x1" and
             0 < quantity(r["blockNumber"]) <= quantity(snap["head"]["number"]), "invalid_candidate")
    numbers = list(dict.fromkeys(r["blockNumber"] for r in records))
    blocks = reader.batch([_block(n) for n in numbers])
    by_height = {}
    for n, b in zip(numbers, blocks, strict=True):
        need(b["number"] == n)
        by_height[n] = dict(**_head(b), transactions=b["transactions"])
    for i, receipt in zip(candidates, records, strict=True):
        snap["jobs"][i]["payment"] = dict(receipt=receipt, block=by_height[receipt["blockNumber"]])


def observe(*, transfers=True):
    readers = [Reader(p) for p in PROVIDERS]
    final = []
    for reader in readers:
        chain, h = reader.batch([("eth_chainId", []), _block("finalized")])
        need(chain == hex(CHAIN), "wrong_chain")
        final.append(_head(h))
    pinned = min(final, key=lambda f: quantity(f["number"]))
    snapshots = []
    for reader, h in zip(readers, final, strict=True):
        s = _views(reader, h["number"], pinned["number"])
        need(s["head"] == pinned, "block_disagreement")
        snapshots.append(s)
    preliminary = compare(*snapshots, now=int(time.time()))
    need(preliminary["state"] == "observed", preliminary.get("reason", "view_disagreement"))
    if transfers and preliminary["totals"]["without_receipt"]:
        cand = _discovery(snapshots[0])
        for reader, snap in zip(readers, snapshots, strict=True):
            _receipts(reader, snap, cand)
    return snapshots


def main(args):
    if args not in (["--observe"], ["--counters"]):
        print("Choose --counters or --observe for a one-time public network comparison.", file=sys.stderr)
        return 2
    try:
        pair = observe(transfers=args == ["--observe"])
        result = compare(*pair, now=int(time.time()))
    except (OSError, http.client.HTTPException, ValueError, KeyError, IndexError,
            AttributeError, TypeError, OverflowError, RecursionError) as exc:
        from agentguild_awards import AUTHORITY
        result = dict(state="hold", reason=str(exc) if isinstance(exc, Hold) else "read_failed", **AUTHORITY)
    print(json.dumps(result, sort_keys=True))
    return 0 if result["state"] == "observed" else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
