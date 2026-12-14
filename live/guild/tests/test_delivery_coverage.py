"""Aggregate-only offline example, real signed counterexample and public chain brackets."""
from copy import deepcopy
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
