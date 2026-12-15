"""Run deterministic lookups against inert rows. No tools from the catalogue are called."""
import argparse
from collections import Counter
from functools import lru_cache
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from offer import (ARMS, FIELDS, LIMITS, NAMESPACE, SHOCKS, TERMS, Query, check, choose,
                   condition, digest, rank, require, validate, view, wire)

WEIGHTS = "446a9538cb6c348e3516120d7c08b09f57c36495e2acfffe59a5bf8b0cfb1a2d"
URL = "https://openaipublic.blob.core.windows.net/encodings/o200k_base.tiktoken"
NOW = 1797345494
PAGES = ("cd4e10d6dc54854c4601b5e34579fcf2a950d618188686645c76aaaf67f92350",
         "d65ad27a5a61e75f2a15527847c86ec1e3a0bf8ad6f6ed9ade1728dbc1444e88",
         "5a9e8dc7096c7337e0f04b9f2c7d00df5acc92bb67883c1c60ecb37545e9aa62")


def encoding(file):
    # Keep the challenge offline. Populate an isolated cache only from the checked file.
    from hashlib import sha1
    import tiktoken
    require(tiktoken.__version__ == "0.14.0", "tokenizer version")
    data = file.read_bytes()
    require(sha256(data).hexdigest() == WEIGHTS, "o200k_base merge data")
    with TemporaryDirectory() as d:
        (Path(d) / sha1(URL.encode()).hexdigest()).write_bytes(data)
        old = os.environ.get("TIKTOKEN_CACHE_DIR")
        os.environ["TIKTOKEN_CACHE_DIR"] = d
        try:
            enc = tiktoken.get_encoding("o200k_base")
        finally:
            if old is None:
                del os.environ["TIKTOKEN_CACHE_DIR"]
            else:
                os.environ["TIKTOKEN_CACHE_DIR"] = old
    require(enc.encode_ordinary("Agent Guild") == [18086, 58404], "tokenizer control")
    return enc


def open_rows(files):
    rows = []
    for p, expected in zip(files, PAGES, strict=True):
        raw = p.read_bytes()
        require(sha256(raw).hexdigest() == expected, "use the frozen page or build a new study")
        page = json.loads(raw)
        require(page["total"] == 410 and page["now"] <= NOW * 1000, "archive time")
        for r in page["offers"]:
            validate(r)
            require(r["payload_hash_recipe"]["fields"] == list(FIELDS)
                    and r["payload_hash_recipe"]["algorithm"] == "sha256", "preimage")
            rows.append(r)
    require([r["offer_id"] for r in rows] == list(range(410, 0, -1)), "complete pagination")
    available = [r for r in rows if r["state"] == "open"]
    require(len(available) == 47 and all(r["expiry"] > NOW + 3 and not r["withdrawn_at"]
            and not r["mod_state"] and not r["closed_because"] for r in available), "open set")
    return [validate(r) for r in available]


def reconstruct(files, roster):
    """Use the same 47 exact offers from other locally saved pages, ignoring later display state."""
    pins = json.loads(roster.read_text(encoding="utf8"))
    require(pins["at"] == NOW and pins["namespace"] == NAMESPACE and len(pins["rows"]) == 47,
            "snapshot identity")
    expected = dict(pins["rows"])
    require(len(expected) == 47 and sorted(expected, reverse=True) == list(expected), "roster ordering")
    found = {}
    for p in files:
        data = json.loads(p.read_bytes())
        for item in data["offers"] if "offers" in data else [data]:
            ix = item["offer_id"]
            if ix not in expected:
                continue
            entry = validate(item)
            require(expected[ix] == entry["payload_hash"] and entry["expiry"] > NOW + 3,
                    "offer conflicts with the pin")
            found[ix] = entry
    require(found.keys() == expected.keys(), "incomplete set")
    return [found[ix] for ix in expected]


def title_comparison(rows):
    """Post-hoc quote deltas. A literal mention is not an offer to do the work."""
    changes = []
    for word in TERMS:
        for cap, limit in LIMITS:
            q = Query(word, cap, limit)
            def search(arm):
                return choose(view(rows, q, arm, NOW), q, arm, NOW)
            a, b = search("full"), search("titles")
            if not a or (b and a[0]["offer_id"] == b[0]["offer_id"]):
                continue
            changes.append(dict(word=word, max_atomic=cap, window_s=limit,
                                full=a[0]["offer_id"], title=b[0]["offer_id"] if b else None,
                                difference_atomic=rank(b[0])[0]-rank(a[0])[0] if b else None))
    return changes


class Counterparty:
    """Charge messages to the trial, including failures. A cache shares identical read keys only."""
    def __init__(self, count):
        self.count = count
        self.reads = {}

    def exchange(self, counts, request, response, *, cache=False):
        key = wire(request)
        data = wire(response)
        if cache and key in self.reads:
            require(self.reads[key] == data, "inconsistent read in same snapshot")
            counts["cache_hits"] += 1
            return
        if cache:
            self.reads[key] = data
        counts["calls"] += 1
        counts[request["op"] + "_calls"] += 1
        counts["request_tokens"] += self.count(key)
        counts["reply_tokens"] += self.count(data)
        counts["bytes"] += len(key.encode()) + len(data.encode())
        counts[request["op"] + "_reply_tokens"] += self.count(data)


def one(rows, q, arm, shock, endpoint, *, repeat=False):
    """One decision, no fallback or order. Return counters even when no offer is found."""
    require(shock in SHOCKS, "shock")
    c = Counter(tasks=1)
    truth = sorted((r for r in rows if q.matches(r, NOW)), key=rank)
    c["available"] = len(truth)
    c["with_match"] = int(bool(truth))
    options = dict(op="discover", view=arm)
    if arm in ("filtered", "best"):
        options["criteria"] = vars(q)
    page = view(rows, q, arm, NOW)
    endpoint.exchange(c, options, page, cache=True)
    offered = choose(page, q, arm, NOW)
    real_ids = {x["offer_id"] for x in truth}
    candidate_ids = {x["offer_id"] for x in offered}
    c["found"] = len(real_ids & candidate_ids)
    c["invalid_candidates"] = len(candidate_ids - real_ids)
    c["omitted"] = len(real_ids - candidate_ids)
    if not offered:
        c["missed_task" if truth else "no_match"] = 1
        return c
    c["selected"] = 1
    picked = offered[0]
    c["invalid_choice"] = int(picked["offer_id"] not in real_ids)
    c["first_choice"] = int(bool(truth) and truth[0]["offer_id"] == picked["offer_id"])
    original, = (r for r in rows if r["offer_id"] == picked["offer_id"])
    current = original
    if shock.startswith("price_"):
        current = dict(original, amount_atomic=str(int(original["amount_atomic"]) + 1))
        current["payload_hash"] = digest(current)
    exact = picked
    if arm in ("titles", "vocabulary"):
        exact = current if shock == "price_before_assent" else original
        endpoint.exchange(c, dict(op="terms", space=NAMESPACE, offer_id=picked["offer_id"]),
                          exact, cache=True)
    try:
        proposal = condition(picked, exact, q, NOW + 1)
    except ValueError:
        require(shock == "price_before_assent" and exact == current, "unexpected terms error")
        c["held_before_commit"] = 1
        return c
    for _ in range(3 if repeat else 1):
        reply = check(current, proposal, NOW + 2, eligible=shock != "eligibility_withdrawn")
        endpoint.exchange(c, dict(op="admission", condition=proposal), reply)
        require(reply["retry"] is False and reply["authorizes_payment"] is False
                and reply["reserves_work"] is False, "unsafe result")
        if reply["reason"] == "simulated_match":
            require(shock == "stable", "stale admission")
            c["admitted"] = 1
            break
        c["rejections"] += 1
        c[reply["reason"]] += 1
    return c


def summary(c):
    n = c["admitted"]
    keys = ("tasks with_match available found omitted no_match missed_task selected first_choice "
            "invalid_candidates invalid_choice held_before_commit rejections revision_changed "
            "not_eligible admitted calls cache_hits discover_calls terms_calls admission_calls "
            "request_tokens reply_tokens discover_reply_tokens terms_reply_tokens "
            "admission_reply_tokens bytes").split()
    result = {k: c[k] for k in keys}
    result["both_directions"] = c["request_tokens"] + c["reply_tokens"]
    for k in ("calls", "reply_tokens", "both_directions"):
        result[k + "_per_admitted"] = round(result[k] / n, 2) if n else None
    return result


def experiment(rows, count):
    queries = [Query(t, *limits) for t in TERMS for limits in LIMITS]
    require(len(queries) == 36, "task grid")
    def run(arm, shocks, *, warm=False, repeat=False):
        group = Counter()
        server = Counterparty(count)
        for shock in shocks:
            for q in queries:
                result = one(rows, q, arm, shock, server if warm else Counterparty(count), repeat=repeat)
                group.update(result)
        return group
    report = {}
    for arm in ARMS:
        cases = {k: run(arm, [k]) for k in SHOCKS}
        total = sum(cases.values(), start=Counter())
        stable = cases["stable"]
        warm = run(arm, ["stable"], warm=True)
        retry = run(arm, SHOCKS, repeat=True)
        require(total["tasks"] == len(queries) * len(SHOCKS) and
                total["admitted"] == stable["admitted"] == warm["admitted"] == retry["admitted"]
                and total["invalid_choice"] == total["invalid_candidates"] == 0
                and total["admitted"] + total["rejections"] + total["held_before_commit"]
                + total["no_match"] + total["missed_task"] == total["tasks"]
                and retry["rejections"] == 3 * total["rejections"], "accounting")
        if arm != "titles":
            require(stable["first_choice"] == stable["with_match"], "different cheapest match")
        if arm in ("full", "vocabulary", "filtered"):
            require(stable["found"] == stable["available"], "match lost")
        lengths = [count(wire(r)) for r in view(rows, queries[0], arm, NOW)["offers"]]
        report[arm] = dict(by_event={k: summary(c) for k, c in cases.items()}, warm=summary(warm),
                           mixed=summary(total), blind_retries=summary(retry),
                           row_tokens=None if arm in ("filtered", "best") else
                           dict(maximum=max(lengths), under_or_equal_200=sum(n <= 200 for n in lengths),
                                median=sorted(lengths)[len(lengths)//2], count=len(lengths)))
    return report


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("ranks", type=Path)
    ap.add_argument("pages", nargs="+", type=Path)
    ap.add_argument("--reconstruct", action="store_true",
                    help="Rebuild from separately saved listing pages against the local frozen pins")
    opt = ap.parse_args()
    roster = Path(__file__).with_name("snapshot.json")
    rows = reconstruct(opt.pages, roster) if opt.reconstruct else open_rows(opt.pages)
    require(rows == reconstruct(opt.pages, roster), "restored terms or order")
    enc = encoding(opt.ranks)

    @lru_cache(maxsize=1024)
    def count(s):
        return len(enc.encode_ordinary(s))

    print(json.dumps(dict(schema="ag.discover-trial.v1", as_of=NOW, pages=PAGES,
                          original_archive_size=410, open_count=len(rows), words=TERMS, caps=LIMITS,
                          encoding="o200k_base", tokenizer="tiktoken==0.14.0", data_sha256=WEIGHTS,
                          simulated=True, deliveries=None, purchase_authority=False,
                          price_comparison=title_comparison(rows), arms=experiment(rows, count)), indent=2))


if __name__ == "__main__":
    main()
