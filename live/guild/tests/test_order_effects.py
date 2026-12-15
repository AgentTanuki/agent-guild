"""Local effect reconciliation with synthetic orders and a separate oracle."""
from itertools import permutations, product
from pathlib import Path
from copy import deepcopy
import importlib.util
import json
import subprocess
import sys

import pytest

FILE = Path(__file__).resolve().parents[3]/"sdk"/"agentguild_effects.py"
spec = importlib.util.spec_from_file_location("effects", FILE)
sdk = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sdk)
O = dict(order=1, terms=1, attempts=[1, 2])
P = dict(order=2, terms=1, attempts=[3])
A = dict(order=1, attempt=1, terms=1, settlement="confirmed", transfer=1,
         applied=True, effect=11, result=4)
REPLAY = dict(A, attempt=2, applied=False, effect=None)
UNKNOWN = dict(REPLAY, applied=None)
B = dict(A, order=2, attempt=3, effect=12, result=5)


def data(*rows, plans=(O,)):
    return dict(orders=deepcopy(list(plans)), observations=deepcopy(list(rows)))


def compare(*rows, plans=(O,)):
    document = data(*rows, plans=plans)
    snapshot = deepcopy(document)
    result = sdk.compare(document)
    assert document == snapshot
    assert all(result[k] is False for k in ("authorizes_payment", "authorizes_replay",
                                            "authorizes_execution", "exactly_once_proven",
                                            "delivery_proven"))
    assert result["needs_review"] == [i["order"] for i in result["orders"]
                                     if i["state"] != "consistent_observations"]
    return result["orders"]


def test_transfer_key_and_operation_key_are_different():
    clean, = compare(A, REPLAY)
    assert clean["state"] == "consistent_observations" and clean["distinct_results"] == 1
    both = compare(A, REPLAY, B, plans=(O, P))
    assert all(d["conflicts"] == ["transfer_assigned_to_multiple_orders"] for d in both)
    clear = compare(A, REPLAY, dict(B, transfer=2), plans=(P, O))
    assert all(d["state"] == "consistent_observations" for d in clear)
    duplicate, = compare(A, dict(REPLAY, transfer=2))
    assert duplicate["distinct_transfers"] == 2 and duplicate["distinct_results"] == 1
    assert duplicate["conflicts"] == ["multiple_transfers"]


def test_cached_result_and_second_execution_are_independent():
    u, = compare(A, UNKNOWN)
    assert u["state"] == "unresolved" and u["gaps"] == ["effect_unknown"]
    assert u["unresolved_attempts"] == [2]
    updated, = compare(A, UNKNOWN, REPLAY)
    assert updated["state"] == "consistent_observations"
    e, = compare(A, dict(A, attempt=2, effect=12))
    assert e["distinct_results"] == e["distinct_transfers"] == 1
    assert e["conflicts"] == ["multiple_effects"]
    conflict, = compare(A, dict(A, attempt=2))
    assert conflict["conflicts"] == ["effect_claimed_by_multiple_attempts"]
    assert conflict["distinct_effects"] == 1


def test_contradictions_survive_duplicates_and_late_reports():
    rows = [A, UNKNOWN, REPLAY, dict(A, attempt=2, effect=12),
            dict(REPLAY, settlement="no_transfer", transfer=None)]
    expected, = compare(*rows)
    assert expected["state"] == "conflict"
    assert expected["conflicts"] == ["effect_conflict", "multiple_effects", "settlement_conflict"]
    for order in permutations(rows):
        assert compare(*order, *order) == [expected]


def test_every_attempt_counts_even_when_another_returned_a_result():
    first, = compare(A, A)
    assert first["missing_attempts"] == first["unresolved_attempts"] == [2]
    assert "attempt_missing" in first["gaps"]
    all_missing, = compare()
    assert all_missing["state"] == "unresolved" and all_missing["missing_attempts"] == [1, 2]
    incomplete, = compare(A, dict(REPLAY, settlement="unknown", transfer=None))
    assert incomplete["gaps"] == ["settlement_unknown"]
    assert compare(A, dict(REPLAY, settlement="no_transfer", transfer=None))[0]["gaps"] == []


def test_individual_result_and_terms():
    assert compare(dict(A, result=None), dict(REPLAY, result=None))[0]["gaps"] == ["result_missing"]
    assert compare(A, dict(REPLAY, result=5))[0]["conflicts"] == ["multiple_results"]
    assert compare(A, dict(UNKNOWN, terms=2))[0]["conflicts"] == ["terms_changed"]
    assert compare(A, dict(UNKNOWN, terms=2))[0]["gaps"] == ["effect_unknown"]
    assert compare(dict(A, terms=2), dict(REPLAY, terms=2))[0]["conflicts"] == ["terms_changed"]
    no = dict(REPLAY, transfer=None, settlement="no_transfer")
    assert compare(dict(no, attempt=1), no)[0]["gaps"] == ["effect_unconfirmed", "transfer_unconfirmed"]


def test_reused_effect_propagates_to_owners_and_equal_result_bytes_do_not():
    rows = compare(A, REPLAY, dict(B, transfer=2, effect=11), plans=(P, O))
    assert all(x["conflicts"] == ["effect_claimed_by_multiple_attempts"] for x in rows)
    rows = compare(A, REPLAY, dict(B, transfer=2, result=A["result"]), plans=(O, P))
    assert all(not x["conflicts"] for x in rows)


@pytest.mark.parametrize("missing", sorted(A))
def test_no_implicit_effect_or_missing_attributes(missing):
    damaged = UNKNOWN.copy()
    del damaged[missing]
    with pytest.raises(ValueError):
        compare(A, damaged)


@pytest.mark.parametrize("patch", [
    {"attempt":3}, {"attempt":1.0}, {"order":2}, {"order":True}, {"terms":0}, {"terms":1.0},
    {"effect":True}, {"result":0}, {"transfer":65536}, {"transfer":None}, {"effect":0},
    {"applied":"false"}, {"applied":0}, {"applied":1}, {"applied":True, "effect":None},
    {"applied":None}, {"applied":False}, {"settlement":"unknown"}, {"settlement":"paid"},
    {"settlement":"no_transfer"}, {"settlement":None}, {"settlement":{}}, {"effect":"wallet"},
    {"result":False}, {"result":65536}, {"nonce":1}, {"result":-1}, {"attempt":False}])
def test_bad_report(patch):
    with pytest.raises(ValueError):
        compare(dict(A, **patch), REPLAY)


@pytest.mark.parametrize("bad", [
    {}, None, dict(orders=[], observations=[]), data(plans=(O, O)), data(plans=(O, dict(P, attempts=[1]))),
    data(plans=(dict(O, attempts=[1, 1]),)), data(plans=(dict(O, attempts=[]),)),
    data(plans=(dict(O, extra=1),)), data(plans=(dict(O, terms=True),)),
    data(plans=(dict(O, attempts=[False]),)), data(plans=(dict(O, attempts=list(range(1,514))),)),
    data(plans=tuple(dict(order=n, terms=1, attempts=[n]) for n in range(1,130))),
    dict(data(), observations=[A]*2049), dict(data(), observations=None), dict(data(), url="ignored")])
def test_expected_orders_and_strict_limits(bad):
    with pytest.raises(ValueError):
        sdk.compare(bad)


def test_all_pairs_against_one_charge_one_effect_reference():
    # Independent predicate on 16 choices per attempt (256 total assignments).
    modes = [(None,None), (False,None), (True,11), (True,12)]
    settlements = [("unknown",None), ("no_transfer",None), ("confirmed",1), ("confirmed",2)]
    cases = list(product(modes, settlements))
    for (left, money_a), (right, money_b) in product(cases, repeat=2):
        def make(n, e, s):
            return dict(A, attempt=n, applied=e[0], effect=e[1], settlement=s[0], transfer=s[1])
        one, = compare(make(1,left,money_a), make(2,right,money_b))
        charges = {v for v in (money_a[1],money_b[1]) if v is not None}
        ok = ((left[0] is True and right[0] is False) or (right[0] is True and left[0] is False))
        ok = ok and len(charges)==1 and "unknown" not in (money_a[0],money_b[0])
        assert (one["state"] == "consistent_observations") is ok


def test_batch_bound_and_cold_command_line():
    doc = data(*(A, REPLAY)*1024)
    assert sdk.compare(doc)["needs_review"] == []
    for b, expected_code in ((json.dumps(doc).encode(),0), (b'{"orders":[],"orders":[]}',2),
                             (b'{"n":NaN}',2), (b'[]',2), (b'['*1100+b']'*1100,2),
                             (b' '*(sdk.MAX_INPUT+1),2), (b'\xff',2)):
        result = subprocess.run([sys.executable,str(FILE)], input=b, capture_output=True, timeout=8)
        assert result.returncode == expected_code and not result.stderr
        response = json.loads(result.stdout)
        assert response["authorizes_payment"] is response["authorizes_execution"] is False


def test_bundled_order_examples():
    raw = (FILE.parents[1]/"verifiers/effects/orders.json").read_bytes()
    result = sdk.compare(sdk.decode(raw))
    assert result["needs_review"] == [2,3,4,5,6]
    assert [r["state"] for r in result["orders"]] == [
        "consistent_observations", "unresolved", "conflict", "conflict", "conflict", "conflict"]
    assert all(r["distinct_results"] == 1 for r in result["orders"])
    assert result["orders"][1]["gaps"] == ["effect_unknown"]
    assert result["orders"][2]["conflicts"] == ["multiple_transfers"]
    assert result["orders"][3]["conflicts"] == ["multiple_effects"]
    assert all(r["conflicts"] == ["transfer_assigned_to_multiple_orders"] for r in result["orders"][4:])
