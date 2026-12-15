"""Exact windows and complete observations across the Base cadence change."""
from copy import deepcopy
import importlib
import json
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
try:
    time_search = importlib.import_module("sdk.agentguild_blocktime")
    original = importlib.import_module("sdk.agentguild_recovery")
finally:
    sys.path.pop(0)

START = 1_793_901_601
H = 53_556_127
NONCE = "0x"+"bc"*32
TERMS = dict(payer="0x"+"13"*20, payee="0x"+"31"*20, nonce=NONCE, amount_atomic="6500")
TX = "0x"+"01"*32


def hash_at(n):
    return f"0x{1000+n:064x}"


def block(n):
    # Independently count from the last pre-upgrade block.
    t = START-2-2*(H-1-n) if n < H else START+(n-H)//5
    return dict(number=hex(n), timestamp=hex(t), hash=hash_at(n), parentHash=hash_at(n-1), transactions=[TX])


def logs(height):
    def pad(addr):
        return "0x"+addr[2:].zfill(64)
    common = dict(transactionHash=TX, transactionIndex="0x0", blockHash=hash_at(height),
                  blockNumber=hex(height))
    sender = pad(TERMS["payer"])
    first = dict(**common, address=original.USDC, logIndex="0x1", removed=False, data="0x",
                 topics=[original.USED, sender, NONCE])
    second = dict(first, logIndex="0x2", data=f"0x{6500:064x}",
                  topics=[original.TRANSFER, sender, pad(TERMS["payee"])])
    return dict(**common, status="0x1", logs=[first, second])


class Reader:
    def __init__(self, height=H, final=H+1900):
        self.calls = []
        self.height = height
        self.final = final
        self.receipt = logs(height)
        self.hits = [deepcopy(self.receipt["logs"][0])]
        self.blocks = {}
        self.network = "0x2105"

    @property
    def ranges(self):
        return [(int(p[0]["fromBlock"],16),int(p[0]["toBlock"],16)) for op,p in self.calls
                if op=="eth_getLogs"]

    def __call__(self, method, params):
        self.calls.append((method,params))
        if method == "eth_chainId":
            return self.network
        if method == "eth_getBlockByNumber":
            assert params[1] is False
            n = self.final if params[0]=="finalized" else int(params[0],16)
            return deepcopy(self.blocks.get(n,block(n)))
        if method == "eth_getLogs":
            lo,hi = self.ranges[-1]
            assert 0 <= hi-lo < 100
            assert params[0]["address"] == original.USDC
            assert params[0]["topics"][2] == NONCE
            return [v for v in self.hits if lo<=int(v["blockNumber"],16)<=hi]
        if method == "eth_getTransactionReceipt":
            assert params == [TX]
            return self.receipt
        pytest.fail("unreviewed method")


def run(rpc, first=START, last=START+40):
    outcome = time_search.locate(dict(**TERMS, from_second=first, through_second=last),rpc=rpc)
    assert NONCE not in json.dumps(outcome) and TERMS["payer"] not in json.dumps(outcome)
    for key in ("authorizes_payment","authorizes_replay","delivery_proven","payment_proven"):
        assert outcome[key] is False
    return outcome


def test_boundaries_on_both_sides():
    assert time_search.window(1686789349,1686789349) == (1,1)
    assert time_search.window(1686789350,1686789350) is None
    assert time_search.window(START-2,START-2) == (H-1,H-1)
    assert time_search.window(START-1,START-1) is None
    assert time_search.window(START,START) == (H,H+4)
    assert time_search.window(START-2,START+1) == (H-1,H+9)
    assert time_search.window(START-3600,START-1) == (H-1800,H-1)
    assert time_search.window(START,START+359) == (H,H+1799)
    for lower in range(START-12,START+10):
        for upper in range(lower,START+10):
            direct = [h for h in range(H-10,H+55) if lower<=int(block(h)["timestamp"],16)<=upper]
            wanted = (direct[0],direct[-1]) if direct else None
            assert time_search.window(lower,upper) == wanted


@pytest.mark.parametrize("a,b",[
    (0,0), (True,START), (START,False), (START,"1700000000"), (START,START+1.0),
    (START,None), (START,START-1), (1_686_789_347,START), (START-3602,START-1),
    (START,START+360), (START,2**65), (START-2,START+359)])
def test_no_clipping_and_no_queries(a,b):
    rpc = Reader()
    with pytest.raises(ValueError):
        run(rpc,a,b)
    assert rpc.calls == []


@pytest.mark.parametrize("patch",[
    {"payer":True}, {"payee":TERMS["payer"]}, {"nonce":""}, {"nonce":"0x"+"ee"*31},
    {"amount_atomic":"6500.0"}, {"amount_atomic":6500}, {"extra":"0x"}, {"transaction":TX}])
def test_invalid_private_terms_do_not_leave_the_machine(patch):
    entry = dict(TERMS, from_second=START, through_second=START)
    rpc = Reader()
    with pytest.raises(ValueError):
        time_search.locate({**entry,**patch},rpc=rpc)
    assert not rpc.calls


@pytest.mark.parametrize("offset",[0,1,2,3,4,99,100,101,199,200,204,1799])
def test_all_pages_including_boundary_blocks(offset):
    rpc = Reader(height=H+offset,final=H+1799)
    out = run(rpc,START,START+359)
    assert out["status"] == "matched_finalized_transfer"
    assert out["transaction"] == TX and out["block_number"] == H+offset
    assert out["log_queries"] == len(rpc.ranges) == 18
    assert rpc.ranges == [(H+100*i,H+100*i+99) for i in range(18)]
    assert len(rpc.calls) <= 29


def test_window_with_both_cadences_and_empty_second():
    rpc = Reader(height=H-1,final=H+4)
    assert run(rpc,START-1,START-1)["reason"] == "no_block_at_those_seconds"
    assert not rpc.calls
    assert run(rpc,START-2,START)["status"] == "matched_finalized_transfer"
    assert rpc.ranges == [(H-1,H+4)]


@pytest.mark.parametrize("height",[H-1,H,H+1,H+2,H+3])
def test_partial_final_second_never_leaks_nonce(height):
    rpc = Reader(final=height)
    assert run(rpc,START,START)["reason"] == "whole_window_not_finalized"
    assert not rpc.ranges


def test_no_match_or_late_duplicate_cannot_pass():
    rpc = Reader(height=H-1)
    assert run(rpc)["reason"] == "no_match_in_finalized_window"
    assert rpc.ranges == [(H,H+99),(H+100,H+199),(H+200,H+204)]
    rpc = Reader()
    rpc.hits.append(logs(H+204)["logs"][0])
    assert run(rpc)["reason"] == "ambiguous_authorization"
    assert not any(m=="eth_getTransactionReceipt" for m,_ in rpc.calls)


@pytest.mark.parametrize("patch", [
    {"number":"0x0"},{"timestamp":hex(START+1)},{"number":hex(H+1)},
    {"hash":"0x"+"00"*32},{"parentHash":hash_at(H-2)},{"hash":hash_at(H-1)}])
def test_boundary_mismatch_before_log_query(patch):
    rpc = Reader()
    rpc.blocks[H] = dict(block(H),**patch)
    assert run(rpc)["status"] == "unknown"
    assert not rpc.ranges


def test_wrong_chain_and_conflicting_details():
    rpc = Reader()
    rpc.network = "0x1"
    assert run(rpc)["reason"] == "wrong_chain" and not rpc.ranges
    rpc = Reader()
    rpc.receipt["logs"][1]["data"] = f"0x{6501:064x}"
    assert run(rpc)["status"] == "conflict"
    rpc = Reader()
    rpc.receipt["logs"][0]["topics"][0] = original.CANCELED
    rpc.hits = deepcopy(rpc.receipt["logs"][:1])
    rpc.receipt["logs"].pop()
    assert run(rpc)["status"] == "cancellation_observed"


@pytest.mark.parametrize("fault",["late_page","rewind","bad_hit_time","wrong_page","missing","denied","chain"])
def test_faults_hold_and_do_not_reflect_provider_messages(fault):
    rpc = Reader(height=H+10)
    def broken(method,params):
        out = rpc(method,params)
        if method == "eth_getLogs" and len(rpc.ranges)==2:
            if fault=="late_page":raise OSError("untrusted record "+NONCE)
            if fault=="wrong_page":return rpc.hits
            if fault=="missing":return None
        if method=="eth_getBlockByNumber":
            if fault=="rewind" and params[0]==hex(rpc.final):out["hash"]=hash_at(H+11)
            if fault=="bad_hit_time" and params[0]==hex(rpc.height):out["timestamp"]=hex(START)
        if fault=="chain" and method=="eth_chainId" and rpc.ranges:return "0x1"
        if fault=="denied" and method=="eth_getTransactionReceipt":raise ValueError(NONCE)
        return out
    assert run(broken)["status"] == "unknown"


@pytest.mark.parametrize("move,status",[
    (-5, "unknown"), (0, "matched_finalized_transfer"),
    (1, "matched_finalized_transfer"), (5, "matched_finalized_transfer")])
def test_recheck_finality_after_last_page(move, status):
    rpc = Reader()
    original_tip = rpc.final
    def advance(method, params):
        if method == "eth_getBlockByNumber" and params[0] == "finalized" and rpc.ranges:
            rpc.final += move
        return rpc(method, params)
    out = run(advance)
    assert out["status"] == status
    assert rpc.final == original_tip + move
    if move >= 0:
        assert out["finalized_through"] == original_tip
        assert ("eth_getBlockByNumber", [hex(original_tip), False]) in rpc.calls


def test_maximum_reads_and_last_page_match():
    rpc = Reader(height=H+1798)
    assert run(rpc, START, START+359)["status"] == "matched_finalized_transfer"
    assert len(rpc.calls) == 30 and len(rpc.ranges) == 18
