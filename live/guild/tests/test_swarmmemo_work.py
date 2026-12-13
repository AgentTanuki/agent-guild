"""No connection to SwarmMemo. Exercise only the bounded local decision."""
from copy import deepcopy
import importlib.util
from pathlib import Path

import pytest


spec = importlib.util.spec_from_file_location("screen_work", Path(__file__).resolve().parents[3]
                                               / "sdk" / "swarmmemo_work.py")
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)


WORK = {"service_id":"swarmmemo.com","simulated":False,"state":"open","claimable":True,
        "deadline":500,"reward":{"unit":"credit","state":"held","amount":1000},
        "standing":{"open":1,"results_until":490,"usdc_room":"0.5","paid":9,
                    "tiers":[{"credits":50,"usdc":"0.02"},{"credits":400,"usdc":"0.5"}]}}


def check(work, **options):
    args = dict(now=100,observed_at=99,eligible=True,payout_ready=True)
    result = tool.screen(work, **{**args,**options})
    assert result["reserved_micro_usdc"] == 0 and result["authorizes_work"] is False
    return result


def test_open_seat_and_payout_room_never_reserve_a_reward():
    case = deepcopy(WORK)
    case["request"] = "private task text"
    case["usdc_next"] = [{"usdc_per_result":"0.5","next_open_at":100}]
    cash = check(case)
    assert cash["decision"]=="skip" and cash["reason"]=="usdc_not_reserved"
    assert cash["max_tier_micro_usdc"] == 25 * cash["min_tier_micro_usdc"] == 500000
    assert cash["lowest_credits_if_accepted"]==50
    assert "private task text" not in str(cash) and "request" not in cash
    assert check(case,minimum_credits=51)["reason"]=="credit_floor"
    assert check(case,minimum_credits=50)["decision"]=="consider_credits"
    assert check(case,payout_ready=False)["payout_condition"]=="no_payout_setup"
    assert check(case,eligible=False,minimum_credits=1)["reason"]=="ineligible"
    case["standing"]["tiers"].append({"credits":0})
    assert check(case,minimum_credits=1)["reason"]=="credit_floor"


@pytest.mark.parametrize(("room","label"), [("0","insufficient_room"),("0.019999","insufficient_room"),
    ("0.02","some_tiers_exceed_room"),("0.5","unreserved")])
def test_room_applies_to_each_tier_before_worker_specific_caps(room,label):
    case = deepcopy(WORK)
    case["standing"]["usdc_room"] = room
    assert check(case)["payout_condition"]==label
    case["claimable"] = False
    assert check(case,minimum_credits=1)["reason"]=="no_open_seat"


@pytest.mark.parametrize(("field","bad"), [
    ("standing.usdc_room",None),("standing.usdc_room",0.1),("standing.usdc_room","1e-2"),
    ("standing.usdc_room","0.0010001"),("standing.tiers",[]),("standing.tiers",[{"credits":True}]),
    ("standing.open",False),("standing.open",0),("standing.results_until",99),
    ("standing.blocked_by","pool_short"),("reward.amount",1),("reward.state","released"),
    ("deadline",100),("claimable","true"),("simulated",True),("service_id","other"),
])
def test_incomplete_or_unusable_terms_never_pass(field,bad):
    case = target = deepcopy(WORK)
    *path,key = field.split(".")
    for part in path:
        target = target[part]
    target[key] = bad
    assert check(case,minimum_credits=1)["decision"] in ("skip","recheck")


def test_stale_round_and_ambiguous_policy_do_not_pass():
    for opts in (dict(observed_at=101),dict(observed_at=39),dict(eligible=None),dict(minimum_credits=0),
                 dict(payout_ready=1),dict(minimum_credits=True)):
        assert check(WORK,**{"minimum_credits":1,**opts})["decision"]=="recheck"
    case = deepcopy(WORK)
    case["standing"]["tiers"] = [{"credits":10}]
    del case["standing"]["usdc_room"]
    assert check(case)["payout_condition"]=="credits_only"
    assert check(case,minimum_credits=10)["decision"]=="consider_credits"
