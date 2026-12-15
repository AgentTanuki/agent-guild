"""Aggregate-only offline example, real signed counterexample and public chain brackets."""
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal
from base64 import b64decode
from hashlib import sha256
import importlib.util
import json
from pathlib import Path
import random
import subprocess
import sys

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey


ROOT = Path(__file__).resolve().parents[3]
DATA = ROOT / "verifiers" / "delivery" / "coverage"
SOURCE = ROOT / "sdk" / "agentguild_coverage.py"
CHAIN = "eip155:137"
END = "2026-12-15T00:00:00Z"
OPTS = dict(chain=CHAIN, end=END, days=7)


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "sdk" / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


c = load("agentguild_coverage")
reader = load("agentguild_delivery")


def sample():
    return json.loads((DATA / "synthetic.json").read_bytes())


def local(a, **opts):
    return c.read_local(json.dumps(a).encode(), **{**OPTS, **opts})


def test_sample_aggregates_and_order():
    obj = sample()
    expected = json.loads((DATA / "expected.json").read_bytes())
    got = local(obj)
    assert got == expected
    assert got["input_settlements"] == got["chain_settlements"] == 10
    assert got["settled_in_window"] == 8
    assert got["partition"]["no_http"] == got["partition"]["incomplete_body"] == 1
    assert got["partition"]["full_digest"] == 6
    assert got["statuses_with_full_digest"] == {"200": 4, "202": 1, "503": 1}
    assert got["full_digest_filters"]["other_with_role_and_scope"] == 4
    assert got["distinct_other_endpoints_with_role_and_scope"] == 3
    assert got["full_digest_filters"]["outside_only"] == 1
    assert not any(got[k] for k in ("authorizes_payment", "independent_payers_verified",
                                    "verifies_delivery", "verifies_settlement", "population_estimate"))
    rng = random.Random(552)
    for _ in range(50):
        rng.shuffle(obj["rows"])
        assert local(obj) == expected


def test_published_cohort_supports_the_counts_and_no_inference_of_independence():
    doc = json.loads((DATA / "observed.json").read_bytes())
    source = DATA.parent / "2026-12-14"
    assert sha256((source / "index.json").read_bytes()).hexdigest() == doc["input_sha256"]
    exports = doc["export"]
    assert sum(exports["fields_partition"].values()) == exports["reported_settled"] == 478
    assert exports["export_attempts"] == 579 and exports["polygon_attempts"] == 0
    for name in ("base", "polygon", "polygon_historical_diagnostic"):
        view = doc[name]
        filename = "base.jsonl" if name == "base" else "polygon.jsonl"
        rows = [json.loads(x) for x in (source / filename).read_bytes().splitlines()]
        assert len({r["transaction"] for r in rows}) == view["chain_settlements"]
        assert sum(view["partition"].values()) == len(rows)
        def inside(t):
            return c._time(view["start"]) <= c._time(t) < c._time(view["end"])
        fresh = [r for r in rows if inside(r["block_time"])]
        complete = [r for r in fresh if r["body_sha256"] and inside(r["observed_at"])]
        assert len(fresh) == view["settled_in_window"]
        assert len(complete) == view["partition"]["full_digest"]
        assert len(complete) == sum(view["roles_with_full_digest"].values())
        assert len(complete) == sum(view["statuses_with_full_digest"].values())
        assert view["authorizes_payment"] is view["independent_payers_verified"] is False
        if filename == "polygon.jsonl":
            assert all(r["monitor"] == "Aladdin" for r in rows)
            assert view["full_digest_filters"]["buyer"] == len(complete)
            assert view["full_digest_filters"]["other_payer"] == 0


def test_zeroes_separate_no_rows_missing_http_missing_role_and_prior_work():
    assert local(dict(rows=[], buyers=[1]))["chain_settlements"] == 0
    obj = sample()
    empty = local(obj, chain="eip155:8453")
    assert empty["other_chains"] == 10 and empty["chain_settlements"] == 0
    row = obj["rows"][1]
    obj["rows"] = [row]
    row["settled"] = "2026-12-08T00:00:00Z"
    assert local(obj)["settled_in_window"] == 1
    row["http"]["at"] = None
    assert local(obj)["partition"]["undated_http"] == 1
    row["http"]["at"] = "2026-12-07T23:59:59.999999Z"
    assert local(obj)["partition"]["http_outside_window"] == 1
    row["http"]["at"] = END
    assert local(obj)["partition"]["http_outside_window"] == 1
    row["http"]["at"] = row["settled"]
    row["role"] = "unknown"
    assert local(obj)["full_digest_filters"]["other_with_role"] == 0
    row["role"] = "monitor"
    row["http"]["scope"] = "unspecified"
    assert local(obj)["full_digest_filters"]["other_with_role_and_scope"] == 0
    row["http"]["scope"] = "before_content_decoding"
    assert local(obj)["full_digest_filters"]["other_with_role_and_scope"] == 1
    assert local(obj)["full_digest_filters"]["outside_only"] == 0
    obj["buyers"] = [10, row["payer"]]
    assert local(obj)["full_digest_filters"]["other_payer"] == 0
    row["http"] = None
    assert local(obj)["partition"]["no_http"] == 1
    assert local(obj, days=1)["partition"]["before_window"] == 1


def test_collision_across_chain_and_known_payers():
    obj = sample()
    alias = deepcopy(obj["rows"][1])
    alias.update(role="monitor", chain="eip155:8453")
    obj["rows"].append(alias)
    assert local(obj)["full_digest_filters"]["outside_only"] == 1
    alias.update(chain=CHAIN, tx=999, http=None)
    assert local(obj)["full_digest_filters"]["outside_only"] == 0
    alias["role"] = "seller_test"
    assert local(obj)["full_digest_filters"]["outside_only"] == 0
    alias["role"] = "outside"
    alias["recipient"] = obj["rows"][1]["payer"]
    assert local(obj)["full_digest_filters"]["outside_only"] == 0
    alias["tx"] = obj["rows"][1]["tx"]
    assert local(obj)["error"] == "invalid_sample"


@pytest.mark.parametrize("field,value", [
    ("chain", "eip155:0137"), ("payer", 0), ("tx", True), ("endpoint", "https://example.invalid"),
    ("settled", "2026-12-08"), ("settled", END + "Z"), ("role", "verified"),
    ("recipient", 2**53), ("private", "secret-canary"), ("http", 42),
    ("http.sha256", "a" * 63), ("http.sha256", "0" * 64), ("http.sha256", ["secret-canary"]),
    ("http.scope", "incomplete"), ("http.scope", "wire"), ("http.status", 0), ("http.status", True),
    ("http.status", 600), ("http.bytes", 0.5), ("http.bytes", -1), ("http.at", "2026-12-32T00:00:00Z"),
])
def test_invalid_row_rejects_entire_sample_even_on_other_chain(field, value):
    o = sample()
    r = o["rows"][0]
    r["chain"] = "eip155:1"
    if "." in field:
        r["http"][field.split(".")[-1]] = value
    else:
        r[field] = value
    assert local(o) == {"error": "invalid_sample", "authorizes_payment": False}


def test_cli_never_echoes_records_or_identifiers_and_fails_closed():
    cmd = [sys.executable, "-I", str(SOURCE), "--chain", CHAIN, "--end", END, "--days", "7"]
    payload = (DATA / "synthetic.json").read_bytes()
    proc = subprocess.run(cmd, input=payload, capture_output=True, check=True)
    assert json.loads(proc.stdout) == local(sample()) and not proc.stderr
    assert not any(h["http"]["sha256"].encode() in proc.stdout for h in sample()["rows"]
                   if h["http"] and h["http"]["sha256"])
    proc = subprocess.run(cmd, input=b'{"unauthorised":"secret-canary"}', capture_output=True)
    assert proc.returncode == 1 and not proc.stderr and b"secret" not in proc.stdout
    for raw in (b'{"rows":[],"buyers":[1],"buyers":[2]}', b"[", b"\xff", b"[" * 2000,
                b"x" * (c.MAX_SIZE + 1)):
        assert c.read_local(raw, **OPTS)["error"] == "invalid_sample"
    for value in (None, [], [False], [1, 1], [0], list(range(1, 258))):
        assert local({"rows": [], "buyers": value})["error"] == "invalid_sample"
    for n in (0, 8, 2.0, True):
        assert local(sample(), days=n)["error"] == "invalid_sample"


def test_review_counts_and_boundary_stamps():
    data = json.loads((DATA / "polygon-review.json").read_bytes())
    assert data["catalogue_endpoints"] == 14 and data["population_rate"] is None
    l1 = data["l1"]
    assert len(l1["counts"]) == 12
    assert sum(l1["counts"].values()) == l1["all_attempts"] == 25163
    assert CHAIN not in l1["counts"] and l1["polygon_paid_attempts"] is None
    assert data["settlement_index"] == {"status":"never_read", "last_read":None}
    scope = data["export"]
    assert sum(scope["fields_partition"].values()) == scope["reported_settled"] == 478
    assert scope["evm_labelled_settlements"] == 383 and scope["distinct_evm_payer_labels"] == 1
    async_info = data["settled_202_all_base"]
    stats = async_info["buckets"]
    count_202 = async_info["dominant_host"]["total"] + async_info["other_hosts"]["rows"]
    assert sum(stats.values()) == count_202 == 108 and async_info["response_hashes"] == 0
    assert sum(async_info["other_hosts"]["labels"].values()) == 58
    assert stats["delivered"] == 54 == (async_info["dominant_host"]["delivered"]
                                        + async_info["other_hosts"]["labels"]["delivered"])
    assert not data["order"] and not data["authorizes_payment"] and not data["authorizes_replay"]

    w = data["window"]
    source = json.loads((DATA / "polygon-edges.json").read_bytes())[1]["result"]
    a, b = source["first_inclusive"], source["stop_exclusive"]
    def coordinate(item):
        t = datetime.fromtimestamp(item["timestamp"], timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        return f'{item["number"]} {t} {item["hash"]}'
    expected = f'{CHAIN} [b0,b1) UTC\nb0 {coordinate(a)}\nb1 {coordinate(b)}\n'
    assert w["ascii"] == expected and (DATA / "boundary.txt").read_bytes() == expected.encode("ascii")
    assert w["heights"] == b["number"] - a["number"] == 403185
    assert w["seconds"] == b["timestamp"] - a["timestamp"] == 604800
    assert w["seconds_per_interval_6dp"] == format(Decimal(604800)/403185, ".6f")
    assert sha256(expected.encode()).hexdigest() == w["sha256"]
    assert sha256(expected.rstrip().encode()).hexdigest() != w["sha256"]

    def decode(s):
        return b64decode(s + "="*(-len(s)%4), altchars=b"-_", validate=True)
    receipts = json.loads((DATA / "review-stamps.json").read_bytes())
    for i, receipt in enumerate(receipts):
        raw = receipt["payload"].encode()
        key = decode(receipt["public_key"])
        assert sha256(key).hexdigest() == receipt["key_id"] == (
            "be1b4ee432dc9e21dcc367a6be4a5c0fb55cf1535663b5a5489dcd8cc56d4e22")
        Ed25519PublicKey.from_public_bytes(key).verify(decode(receipt["signature"]), raw)
        fields = ("schema", "service_id", "key_id", "hash", "seq", "time")
        assert json.loads(raw) == {k:receipt[k] for k in fields}
        assert receipt["schema"] == "swarmmemo-notary/1" and receipt["service_id"] == "swarmmemo.com"
        assert receipt["seq"] == 5806+i
        assert receipt["hash"] == [data["source"]["sha256"], w["sha256"]][i]
    assert len(receipts) == 2 and receipts[0]["time"] < receipts[1]["time"]


def test_reported_window_bytes_and_distinct_exclusions():
    buf = (DATA / "window-policy.json").read_bytes()
    policy = json.loads(buf)
    assert json.dumps(policy, sort_keys=True, separators=(",", ":")).encode("ascii") == buf
    assert len(buf) == 1298
    assert sha256(buf).hexdigest() == "b0f56cc7838da7a01834189b34d689287d3b98264a70dcef9261321ae393df8b"
    assert policy["schema"] == "ag/polygon-window/1" and policy["chain"] == CHAIN
    assert policy["rate"] is policy["rate_denominator"] is None
    assert policy["authorizes_payment"] is False
    source = (DATA / "polygon-review.json").read_bytes()
    assert sha256(source).hexdigest() == policy["polygon_review_sha256"]
    assert policy["state_as_of"] == json.loads(source)["source"]["publisher_as_of"]
    counts = json.loads((DATA / "observed.json").read_bytes())
    retrieved = policy["retrieval_window"]
    parse = datetime.fromisoformat
    assert retrieved["publisher_bounds"] is None and retrieved["days_requested"] == 7
    assert retrieved["payer_exclusion"] == "none" and retrieved["blank_network"] == 50
    assert retrieved["all_attempts"] == counts["export"]["export_attempts"] == 579
    assert retrieved["polygon_labelled"] == counts["export"]["polygon_attempts"] == 0
    assert parse(retrieved["attempts_read"]) == parse(counts["export"]["source"]["time"])
    assert parse(retrieved["delivery_read"]) == parse(counts["export"]["compared"]["time"])
    assert (parse(retrieved["first_attempt"]) < parse(retrieved["last_attempt"])
            < parse(retrieved["delivery_read"]) < parse(retrieved["attempts_read"]) < parse(policy["state_as_of"]))
    view = policy["buyer_screen"]
    assert view["payer_set_size"] == 1 and view["applies_to"] == "full_digest"
    assert view["role_filter"] == "none" and view["payer_exclusion"] == "payer in buyer wallet set"
    for obs, key in (("polygon", "recent"), ("polygon_historical_diagnostic", "historical")):
        group, row = counts[obs], view[key]
        assert view["bounds"] == group["convention"] == "[start,end)"
        assert row["start"] == group["start"] and row["end"] == group["end"]
        assert (parse(row["end"]) - parse(row["start"])).total_seconds() == 604800
        assert group["chain_settlements"] == view["all_polygon"] == 8
        assert row["in_window"] == group["settled_in_window"]
        assert row["full_digest"] == group["partition"]["full_digest"]
        assert row["excluded"] == group["full_digest_filters"]["buyer"]
        assert row["remaining"] == row["full_digest"] - row["excluded"] == 0
    assert view["historical"]["excluded"] == 7 and view["recent"]["excluded"] == 0


def test_two_real_windows_and_mixed_provider_evidence():
    pairs = json.loads((DATA / "polygon-edges.json").read_bytes())
    for d, first, stop in zip(pairs, (98127549, 98579418), (98530742, 98982603), strict=True):
        assert d["end"] - d["start"] == 604800
        a, b = [{int(h["number"], 16): h for h in x["headers"]} for x in d["views"]]
        assert d["views"][0]["source"] != d["views"][1]["source"]
        def play():
            return c.block_window(a.__getitem__, b.__getitem__, lower=d["lower"], upper=d["upper"],
                                  start=d["start"], end=d["end"])
        got = play()
        assert got == d["result"]
        assert got["first_inclusive"]["number"] == first
        assert got["stop_exclusive"]["number"] == stop
        assert got["checked_per_source"] == 4
        for n in list(b):
            for k in ("number", "timestamp", "hash", "parentHash"):
                tmp = b[n][k]
                b[n][k] = "0x1" if k in ("number", "timestamp") else "0x" + "b" * 64
                with pytest.raises(ValueError):
                    play()
                b[n][k] = tmp
        a[first]["parentHash"] = b[first]["parentHash"] = "0x" + "e" * 64
        with pytest.raises(ValueError):
            play()


def test_binary_search_irregular_block_intervals_and_empty_window():
    rng = random.Random(137)
    times = [1000]
    for _ in range(512):
        times.append(times[-1] + rng.randint(1, 6))
    def digest(n):
        return "0x" + sha256(str(n).encode()).hexdigest()
    def fetch(n):
        return {"number": hex(n), "hash": digest(n), "parentHash": digest(n-1),
                "timestamp": hex(times[n])}
    bounds = dict(lower=1, upper=512)
    for _ in range(300):
        start, end = sorted(rng.sample(range(times[1]+1, times[-1]+1), 2))
        got = c.block_window(fetch, lambda n: fetch(n), **bounds, start=start, end=end)
        want = [next(i for i, t in enumerate(times) if t >= target) for target in (start, end)]
        assert [got["first_inclusive"]["number"], got["stop_exclusive"]["number"]] == want
        assert got["heights"] == want[1] - want[0] and got["checked_per_source"] <= 22
    j = next(i for i in range(2, 510) if times[i+1] - times[i] > 2)
    got = c.block_window(fetch, lambda n: fetch(n), **bounds, start=times[j]+1, end=times[j]+2)
    assert got["heights"] == 0
    for first, stop in [(times[1], times[-1]), (times[1]+1, times[-1]+1), (1200,1200)]:
        with pytest.raises(ValueError):
            c.block_window(fetch, lambda n: fetch(n), **bounds, start=first, end=stop)


def test_matching_transfer_but_different_method_holds_both_orders():
    pair = json.loads((DATA / "changed-method.json").read_bytes())
    old, new = pair
    assert old["receipt"]["tx_ref"] == new["receipt"]["tx_ref"]
    assert [x["receipt"]["method"] for x in pair] == ["POST", "GET"]
    assert new["receipt"]["supersedes"] == old["receipt_sha256"]
    for item in pair:
        payload = b"vet402-purchase-receipt.v1." + reader._canonical(item["receipt"])
        assert sha256(payload).hexdigest() == item["receipt_sha256"]
        Ed25519PublicKey.from_public_bytes(reader._decode(reader.PUBLIC, 32)).verify(
            reader._decode(item["signature"]["value"], 64), payload)
    for items in (pair, pair[::-1]):
        res = reader.inspect(items, purchase_id="a89e7f85-8094-428c-a9bc-d57b49ba9011",
                             previous_sha256=old["receipt_sha256"])
        assert res["state"] == "hold" and res["reason"] == "observation_changed"
        assert res["authorizes_payment"] is False
