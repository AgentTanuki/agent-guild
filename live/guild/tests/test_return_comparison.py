"""Independent brute-force checks for a local, observational comparison."""
from copy import deepcopy
import importlib.util
import itertools
import json
from math import factorial
from pathlib import Path
import random
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[3]
SRC = ROOT / "sdk/agentguild_returns.py"
SPEC = importlib.util.spec_from_file_location("ag_returns", SRC)
sdk = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(sdk)
RAW = (ROOT / "verifiers/returns/topups.json").read_bytes()
EXAMPLE = json.loads(RAW)
STAGES = ("events_only", "with_exclusions", "with_reports")


def row(n, s=1, r=2, v="1610000"):
    return dict(event=n, sender=s, recipient=r, atomic=v)


def check_limits(d):
    for flag in ("proves_refund", "authorizes_payment", "authorizes_refund", "authorizes_replay", "authorizes_work"):
        assert d[flag] is False


def test_examples():
    a = sdk.decode(RAW)
    assert [a[k]["assignments"] for k in STAGES] == ["12", "2", "1"]
    assert a["state"] == "one_assignment"
    assert a["events_only"]["payments"][0]["possible_returns"] == [3, 6, 7]
    assert a["with_exclusions"]["returns"] == [
        dict(event=3, possible_payments=[2]), dict(event=6, possible_payments=[4, 5]),
        dict(event=7, possible_payments=[4, 5])]
    assert a["with_reports"]["payments"][0]["may_lack_return"]
    assert a["with_reports"]["payments"][0]["possible_returns"] == []
    check_limits(a)
    for r in a["with_reports"]["returns"]:
        assert len(r["possible_payments"]) == 1
    other = deepcopy(EXAMPLE)
    other["reported_pairs"] = [[2, 3], [4, 7], [5, 6]]
    b = sdk.compare(other)
    # A false but compatible claim cannot be distinguished from a true one.
    assert b["events_only"] == a["events_only"]
    assert b["with_reports"] != a["with_reports"]
    assert b["comparison_sha256"] != a["comparison_sha256"]
    check_limits(b)


def test_sort_and_disjoint_reports():
    data = deepcopy(EXAMPLE)
    for key in ("payments", "returns", "reported_pairs"):
        data[key].reverse()
    assert sdk.compare(data) == sdk.compare(EXAMPLE)
    plain = sdk.compare({**data, "reported_pairs": [], "reported_unreturned": []})
    assert plain["state"] == "ambiguous"
    plain["with_reports"]["payments"].clear()
    assert len(plain["events_only"]["payments"]) == 4


def demo(payments, returns, omit=None, links=None):
    return {**EXAMPLE, "payments": payments, "returns": returns,
            "reported_pairs": links or [], "reported_unreturned": omit or []}


def test_forced_and_unmatched():
    d = sdk.compare(demo([row(1), row(3)], [row(2, 2, 1), row(4, 2, 1)]))
    assert d["with_reports"]["returns"][-1]["possible_payments"] == [3]
    assert d["with_reports"]["payments"][0]["may_lack_return"] is False
    a = sdk.compare(demo([row(1), row(2)], [row(3, 2, 1)]))
    assert a["events_only"]["assignments"] == "2"
    assert all(r["may_lack_return"] for r in a["events_only"]["payments"])
    b = sdk.compare(demo([row(1), row(2)], []))
    assert b["state"] == "no_returns"
    assert b["events_only"]["assignments"] == "1"
    assert all(p["may_lack_return"] for p in b["events_only"]["payments"])
    check_limits(b)


@pytest.mark.parametrize("payment,credits", [
    (row(2), [row(1, 2, 1)]), (row(1), [row(2)]), (row(1), [row(2, 2, 3)]),
    (row(1), [row(2, 3, 1)]), (row(1), [row(2, 2, 1, "1609999")]),
    (row(1), [row(2, 2, 1, "1610001")]), (row(1), [row(2, 2, 1), row(3, 2, 1)]),
    (row(1), [row(2, 2, 1, "805000"), row(3, 2, 1, "805000")]),
])
def test_hypothesis_conflicts(payment, credits):
    out = sdk.compare(demo([payment], credits))
    check_limits(out)
    assert out["state"] == "inconsistent"
    assert out["events_only"] == dict(state="inconsistent", assignments="0", payments=[], returns=[])


def test_wrong_report_does_not_rewrite_base():
    for change in [{"reported_pairs": [[5, 3]]}, {"reported_pairs": [], "reported_unreturned": [1, 2]}]:
        d = sdk.compare({**EXAMPLE, **change})
        assert d["with_reports"]["assignments"] == "0"
        assert d["events_only"]["assignments"] == "12"
        assert d["state"] == "inconsistent"


def brute(doc, pinned, excluded):
    payments = {x["event"]: x for x in doc["payments"]}
    credits = {x["event"]: x for x in doc["returns"]}
    paid = set(payments) - set(excluded)

    def fits(n, c):
        x, y = payments[n], credits[c]
        return (n < c and x["sender"] == y["recipient"] and x["recipient"] == y["sender"]
                and x["atomic"] == y["atomic"])

    all_maps = []
    for perm in itertools.permutations(paid, len(credits)):
        m = dict(zip(credits, perm))
        if all(m[c] == n for n, c in pinned) and all(fits(p, c) for c, p in m.items()):
            all_maps.append(m)
    return all_maps


def test_against_independent_enumeration():
    rnd = random.Random(41)
    mixed = [("1", 1, 2), ("2", 1, 2), ("1", 1, 3), ("1", 2, 1)]
    for i in range(1100):
        size = rnd.randint(1, 6)
        n = rnd.randint(0, min(5, size + 1))
        ids = list(range(1, size + n + 1))
        if i % 3:
            rnd.shuffle(ids)
        keys = mixed if i % 2 else mixed[:1]
        payments, credits = [], []
        for event in ids[:size]:
            val, a, b = rnd.choice(keys)
            payments.append(row(event, a, b, val))
        for event in ids[size:]:
            val, a, b = rnd.choice(keys)
            credits.append(row(event, b, a, val))
        omit = ids[:1] if i % 5 == 0 else []
        links = [[ids[size-1], ids[size]]] if size > len(omit) and n and i % 4 == 0 else []
        d = demo(payments, credits, omit=omit, links=links)
        result = sdk.compare(d)
        check_limits(result)
        for k, constraints in enumerate((([], []), ([], omit), (links, omit))):
            expected = brute(d, *constraints)
            got = result[STAGES[k]]
            assert got["assignments"] == str(len(expected))
            if not expected:
                assert not got["returns"] and not got["payments"]
                continue
            assert len(got["payments"]) == size and len(got["returns"]) == n
            for r in got["returns"]:
                assert r["possible_payments"] == sorted({m[r["event"]] for m in expected})
            for p in got["payments"]:
                assert p["may_lack_return"] is any(p["event"] not in m.values() for m in expected)
                assert p["possible_returns"] == sorted(
                    {c for m in expected for c, v in m.items() if v == p["event"]})


def test_exact_counts_beyond_js_number_precision():
    d = sdk.compare(demo([row(i) for i in range(1, 33)], [row(i, 2, 1) for i in range(33, 65)]))
    assert d["events_only"]["assignments"] == str(factorial(32))
    assert d["with_reports"]["returns"][0]["possible_payments"] == list(range(1, 33))
    assert not any(x["may_lack_return"] for x in d["with_reports"]["payments"])
    check_limits(d)


@pytest.mark.parametrize("k,v", [
    ("asset", "USDC"), ("schema", 1), ("network", "eip155:1"), ("address", "invented"),
    ("reported_pairs", [[1, 3]]), ("reported_pairs", [[2, 3], [4, 3]]), ("reported_pairs", [[2, 3], [2, 6]]),
    ("reported_pairs", [[3, 2]]), ("reported_pairs", [2, 3]), ("reported_pairs", [[2, True]]),
    ("reported_unreturned", [1, 1]), ("reported_unreturned", [3]), ("reported_unreturned", [4]),
    ("payments", []), ("payments", [row(1)]*2), ("payments", [row(3)]),
    ("payments", [row(i) for i in range(1, 34)]), ("returns", [row(1, 2, 1)]),
    ("returns", [row(3, 2, 1)]*2), ("returns", None)
])
def test_envelope(k, v):
    with pytest.raises(ValueError):
        sdk.compare({**EXAMPLE, k: v})


@pytest.mark.parametrize("k,v", [
    ("event", 0), ("event", True), ("event", 65), ("sender", 129), ("sender", 2),
    ("recipient", 0), ("recipient", 2.0), ("name", "new"), ("atomic", "01"),
    ("atomic", ""), ("atomic", 1), ("atomic", "0"), ("atomic", "1.0"), ("atomic", "1e6"),
    ("atomic", "1\n"), ("atomic", "-1"), ("atomic", str(2**256)), ("atomic", "１"),
])
def test_bad_field(k, v):
    data = deepcopy(EXAMPLE)
    data["payments"][0][k] = v
    with pytest.raises(ValueError):
        sdk.compare(data)


@pytest.mark.parametrize("data", [
    b"{", b"\xff", b"null", b"[]", b'{"x":1,"x":1}', b'{"a":NaN}', b'{"b":Infinity}',
    b"1e5", b'{"f":1.0}', b'{"f":1234}', RAW + b" " * 32768, b"["*2000+b"]"*2000,
    RAW.replace(b'"event": 1', b'"event": 2, "event": 1'), b'{"schema":1,' + RAW[1:]
])
def test_wire_errors(data):
    with pytest.raises(ValueError):
        sdk.decode(data)


def test_cli():
    for data, code in [(b"secret", 2), (RAW, 0)]:
        r = subprocess.run([sys.executable, str(SRC)], input=data, capture_output=True, timeout=10)
        assert r.returncode == code and not r.stderr and b"secret" not in r.stdout
        result = json.loads(r.stdout)
        check_limits(result)
        if not code:
            assert result == sdk.decode(data)
        else:
            assert result["state"] == "invalid_input"
