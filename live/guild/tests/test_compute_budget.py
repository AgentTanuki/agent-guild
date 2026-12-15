"""Standalone buyer module. No network, credentials, rents or external fixtures."""
from decimal import localcontext
from fractions import Fraction
from hashlib import sha256
import importlib.util
import io
import json
from pathlib import Path
import sys

import pytest

SOURCE = Path(__file__).resolve().parents[3] / "sdk" / "agentguild_compute.py"
spec = importlib.util.spec_from_file_location("ag_compute", SOURCE)
sdk = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sdk)
ONE = "00000000-0000-4000-8000-000000000001"
TWO, THREE = ONE[:-1]+"2", ONE[:-1]+"3"
SAMPLE = dict(id=ONE, gpu_count=2, available_gpu_count=2, min_rentable_gpu_count=1,
              gpu_model="H100 80GB HBM3", tier="secure", gpu_memory_gb=80, country_code="SE",
              gpu_interconnect="nvlink", available_now=True, price_per_gpu_hour=2.8,
              price_per_node_hour=5.6, last_verified_at="2026-12-15T11:00:00.0Z")
BULK = dict(SAMPLE, id=TWO, gpu_count=8, available_gpu_count=8, min_rentable_gpu_count=8,
            price_per_gpu_hour=1.99, price_per_node_hour=15.92, tier="spot")
SPOT = dict(SAMPLE, id=THREE, gpu_model="H100 PCIe", tier="spot",
            price_per_gpu_hour=2, price_per_node_hour=4)
POLICY = dict(models=["H100 PCIe","H100 80GB HBM3"], tiers=["secure","spot"], gpu_count=1,
              max_billed_seconds=3600, budget_usd_micros=3_000_000, reserved_usd_micros=200_000,
              feed_ttl_seconds=120, verification_ttl_seconds=1800)
FIRST = "2026-12-15T11:10:40Z"
NEXT = "2026-12-15T11:10:41.000001+00:00"
NOW = "2026-12-15T11:11:00Z"


def full(*nodes, at=FIRST):
    return json.dumps(dict(generated_at=at,count=len(nodes),nodes=nodes)).encode()


def trial(*nodes, at=FIRST, now=NOW, policy=POLICY, pin=None):
    raw=full(*nodes,at=at)
    doc=sdk.screen(raw,policy=policy,now_utc=now,pin=pin)
    assert doc["snapshot_sha256"]==sha256(raw).hexdigest()
    assert not any(doc[k] for k in ("authorizes_replay","authorizes_payment","authorizes_rental",
                                    "reservation_proven","total_cost_proven"))
    assert bool(doc["candidates"])==(doc["state"]=="compare_only")
    assert not (doc["blockers"] and doc["candidates"])
    assert all(not x["reasons"] for x in doc["candidates"])
    assert all("pin" not in x for x in doc["blocked"])
    return doc


def pinned():
    return trial(SAMPLE)["candidates"][0]["pin"]


def test_lower_unit_price_can_exceed_total_cap():
    out=trial(SAMPLE,BULK,SPOT)
    a,b=out["candidates"]
    assert a["node"]==THREE and a["compute_usd_micros"]==2_000_000
    assert b["node"]==ONE and b["remaining_usd_micros"]==0
    c,=out["blocked"]
    assert c["node"]==TWO and c["priced_count"]==8 and c["compute_usd_micros"]==15_920_000
    assert c["reasons"]==["requires_larger_order","over_budget"]
    assert trial(BULK,policy=dict(POLICY,budget_usd_micros=100_000_000))["state"]=="hold"
    assert trial(BULK,policy=dict(POLICY,budget_usd_micros=100_000_000,gpu_count=8))["candidates"]


def test_minimum_does_not_silently_expand_even_with_money_left():
    p=dict(POLICY,gpu_count=3,budget_usd_micros=30_000_000)
    assert trial(BULK,policy=p)["blocked"][0]["reasons"]==["requires_larger_order"]
    assert trial(SAMPLE,policy=p)["blocked"][0]["reasons"]==["insufficient_stock"]


def test_introducing_more_time_or_one_extra_micro_is_not_free():
    for key in ("max_billed_seconds","reserved_usd_micros"):
        p=dict(POLICY,**{key:POLICY[key]+1})
        assert trial(SAMPLE,policy=p)["blocked"][0]["reasons"]==["over_budget"]
    assert trial(SPOT,policy=dict(POLICY,tiers=["secure"]))["state"]=="hold"
    assert trial(SPOT,policy=dict(POLICY,models=["H100"]))["state"]=="hold"


def test_do_not_execute_or_reflect_provider_metadata():
    key="secret fixture never displayed"
    row=dict(SAMPLE,provider_notes=key,rent_url="https://untrusted.invalid/"+key)
    doc=trial(row)
    assert key not in json.dumps(doc)
    assert doc["candidates"]==trial(SAMPLE)["candidates"]


@pytest.mark.parametrize("patch,reason",[
    ({"available_now":False},"not_available"),({"available_gpu_count":0},"stock_below_minimum"),
    ({"min_rentable_gpu_count":2,"available_gpu_count":1},"stock_below_minimum"),
    ({"last_verified_at":None},"verification_unknown"),
    ({"last_verified_at":"2026-12-15T11:10:40.000001Z"},"verification_after_snapshot"),
    ({"last_verified_at":"2026-12-15T10:40:59.999999Z"},"verification_expired"),
    ({"last_verified_at":"2026-12-15T11:10:00+01:00"},"verification_unknown"),
    ({"last_verified_at":"2026-02-29T11:11:00Z"},"verification_unknown"),
    ({"gpu_memory_gb":-1},"invalid_node"),({"tier":"unknown"},"invalid_node"),
    ({"gpu_interconnect":"ethernet"},"invalid_node"),({"country_code":"SE\n"},"invalid_node"),
    ({"country_code":True},"invalid_node"),({"gpu_model":" H100 PCIe"},"invalid_node"),
    ({"gpu_model":"H100\n"},"invalid_node"),({"available_now":1},"invalid_node"),
    ({"gpu_count":True},"invalid_node"),({"available_gpu_count":True},"invalid_node"),
    ({"available_gpu_count":3},"invalid_node"),({"min_rentable_gpu_count":3},"invalid_node"),
    ({"price_per_gpu_hour":0},"invalid_node"),({"price_per_node_hour":False},"invalid_node"),
    ({"price_per_node_hour":5.59},"invalid_node"),({"price_per_gpu_hour":True},"invalid_node"),
    ({"price_per_gpu_hour":2.8000001},"invalid_node"),({"price_per_gpu_hour":"2.8"},"invalid_node"),
    ({"price_per_gpu_hour":-2.8},"invalid_node"),
])
def test_bad_or_ineligible_rows_do_not_contaminate_other_nodes(patch,reason):
    doc=trial(dict(SAMPLE,**patch),SPOT)
    assert len(doc["candidates"])==1
    assert reason in doc["blocked"][0]["reasons"]
    assert doc["node_issues"][reason]==1


@pytest.mark.parametrize("key",[
    "available_gpu_count","gpu_count","min_rentable_gpu_count","gpu_memory_gb","available_now",
    "price_per_gpu_hour","gpu_model","tier","last_verified_at"])
def test_optional_feed_fields_may_be_missing(key):
    entry=SAMPLE.copy()
    entry.pop(key)
    assert trial(entry)["state"]=="hold"


@pytest.mark.parametrize("patch",[
    {"models":[[]]}, {"models":["H100 PCIe","H100 PCIe"]},{"tiers":[]},{"tiers":["secure","SECURE"]},
    {"tiers":[None]},{"gpu_count":0},{"gpu_count":False},{"gpu_count":1.0},
    {"max_billed_seconds":True},{"max_billed_seconds":0},{"budget_usd_micros":0},
    {"budget_usd_micros":-1},{"reserved_usd_micros":3_000_001},{"reserved_usd_micros":-1},
    {"feed_ttl_seconds":0},{"verification_ttl_seconds":-1},{"ignore_tier":True},
])
def test_strict_policy(patch):
    with pytest.raises(ValueError):trial(SAMPLE,policy=dict(POLICY,**patch))


@pytest.mark.parametrize("blob",[
    b'null', b'[]', b'\xff', b'{"count":1,"count":0}', b'{"x":NaN}',
    b'{"x":Infinity}', b'{"x":1e999999999999999999999}', b'['*1100+b']'*1100,
    full(SAMPLE).replace(b'"count": 1',b'"count": true'),full(SAMPLE,SAMPLE),full(dict(SAMPLE,id=None)),
    full(dict(SAMPLE,id=ONE+"/../")),full(SAMPLE).replace(b'"count": 1',b'"count": 0'),
    b' '* (sdk.MAX_BYTES+1),full(SAMPLE).decode(),
])
def test_invalid_snapshot_fails_closed(blob):
    with pytest.raises(ValueError):sdk.screen(blob,policy=POLICY,now_utc=NOW)


def test_old_or_future_snapshot_and_validation_clock():
    assert trial(SAMPLE,now="2026-12-15T11:12:40Z")["candidates"]
    assert trial(SAMPLE,now="2026-12-15T11:12:40.000001Z")["blockers"]==["expired_snapshot"]
    assert trial(SAMPLE,now="2026-12-15T11:10:39.999999Z")["blockers"]==["future_snapshot"]
    assert trial(SAMPLE,now="2026-12-15T11:30:00.0Z",at="2026-12-15T11:29:59Z")["candidates"]
    for t in ("now","2026-12-15T10:00:00","2026-12-15T10:00:00.0000001Z",0,None):
        with pytest.raises(ValueError):trial(SAMPLE,now=t)


def test_pin_requires_one_new_snapshot_and_no_substitution():
    pin=pinned()
    assert trial(SAMPLE,pin=pin)["blockers"]==["no_newer_snapshot"]
    assert trial(SPOT,pin=pin,at=NEXT)["blockers"]==["pinned_node_missing"]
    ok=trial(SPOT,SAMPLE,pin=pin,at=NEXT)
    assert ok["inventory_count"]==2 and [row["node"] for row in ok["candidates"]]==[ONE]
    newer=ok["candidates"][0]["pin"]
    assert trial(SAMPLE,pin=newer)["state"]=="hold"
    changed=trial(SPOT,dict(SAMPLE,available_gpu_count=0),pin=pin,at=NEXT)
    assert not changed["candidates"] and changed["blocked"][0]["node"]==ONE


@pytest.mark.parametrize("patch",[
    {"country_code":"NL"},{"gpu_memory_gb":40},{"tier":"spot"},{"gpu_model":"H100 PCIe"},
    {"price_per_gpu_hour":2.7,"price_per_node_hour":5.4},{"gpu_interconnect":"pcie"},
    {"min_rentable_gpu_count":2},{"gpu_count":4,"price_per_node_hour":11.2},
])
def test_pin_checks_the_listing_even_when_it_gets_cheaper(patch):
    doc=trial(dict(SAMPLE,**patch),SPOT,at=NEXT,pin=pinned())
    assert doc["state"]=="hold" and "terms_changed" in doc["blocked"][0]["reasons"]


def test_normalizes_policy_but_holds_on_a_different_cap():
    pin=pinned()
    assert trial(SAMPLE,pin=pin,at=NEXT,policy=dict(POLICY,tiers=["spot","secure"]))["candidates"]
    assert not trial(SAMPLE,pin=pin,at=NEXT,policy=dict(POLICY,budget_usd_micros=3_000_001))["candidates"]
    for value in ([], {}, dict(pin,node="*"),dict(pin,extra=1),dict(pin,terms_sha256="ZZ"*32)):
        with pytest.raises(ValueError):trial(SAMPLE,at=NEXT,pin=value)
    assert trial()["state"]=="hold"


def test_round_up_only_at_the_end():
    with localcontext() as ctx:
        ctx.prec=2
        for units in (1,2,8):
            for seconds in (1,59,3600,3601):
                for usd_micro in (1, 10_002, 999_999, 2_850_005, 123_000_001):
                    p=dict(POLICY,gpu_count=units,max_billed_seconds=seconds)
                    row=dict(SAMPLE,gpu_count=8,available_gpu_count=8,price_per_node_hour=None,
                             price_per_gpu_hour=usd_micro/1_000_000)
                    doc=trial(row,policy=p)
                    item=(doc["candidates"]+doc["blocked"])[0]
                    expected=Fraction(usd_micro*seconds*units,3600)
                    assert expected <= item["compute_usd_micros"] < expected+1


def test_command_line_cannot_disable_pin_with_null(monkeypatch,capsys):
    for args,expected in (([],2),([json.dumps(POLICY),"null"],2),([json.dumps(POLICY)],0)):
        monkeypatch.setattr(sys,"stdin",io.TextIOWrapper(io.BytesIO(full(SAMPLE))))
        assert sdk.main(args)==expected
        out=json.loads(capsys.readouterr().out)
        assert not out["authorizes_payment"]
        if expected:assert out["state"]=="hold"


def test_documented_trial():
    trial_data=json.loads((SOURCE.parents[1]/"verifiers/compute/trial.json").read_bytes())
    def part(name,pin=None):
        d=trial_data[name]
        return sdk.screen(json.dumps(d["inventory"]).encode(),policy=trial_data["policy"],
                          now_utc=d["now"],pin=pin)
    one=part("initial")
    first=trial_data["initial"]["expected"]
    assert [n["compute_usd_micros"] for n in one["candidates"]]==first["candidate_costs_usd_micros"]
    assert [n["reasons"] for n in one["blocked"]]==first["blocked_reasons"]
    second=part("later",one["candidates"][0]["pin"])
    expect=trial_data["later"]["expected_for_original_lowest"]
    assert second["state"]==expect["state"]=="hold" and second["candidates"]==[]
    assert second["blocked"][0]["reasons"]==expect["blocked_reasons"]
    assert second["authorizes_payment"] is expect["authorizes_payment"] is False
    assert second["authorizes_rental"] is expect["authorizes_rental"] is False
    assert part("later")["candidates"][0]["compute_usd_micros"]==1_800_000


def test_submicro_price_and_unsafe_json_integer():
    tiny=full(dict(SAMPLE,price_per_node_hour=None)).replace(b'2.8,',b'1e-999999,')
    assert sdk.screen(tiny,policy=POLICY,now_utc=NOW)["blocked"][0]["reasons"]==["invalid_node"]
    expensive=dict(BULK,price_per_gpu_hour=1_000_000,gpu_count=1024,price_per_node_hour=None,
                   min_rentable_gpu_count=1024)
    assert trial(expensive,policy=dict(POLICY,max_billed_seconds=31_536_000))["state"]=="hold"
