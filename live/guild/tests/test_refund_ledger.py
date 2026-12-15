"""Purely synthetic Base receipts. No RPC, wallet, transfers or settlement."""
from copy import deepcopy
import json
from itertools import permutations
from pathlib import Path

import pytest

from app.artifacts import agentguild_refunds as api


def hexword(n, digits=64):
    return "0x" + format(n, f"0{digits}x")


def transfer(height, tx, pos, start, *amounts):
    block = dict(number=hex(height), timestamp=hex(2*height), hash=hexword(100+height),
                 positions={str(pos):hexword(tx)})
    metadata = dict(blockHash=block["hash"], blockNumber=block["number"],
                    transactionIndex=hex(pos), transactionHash=hexword(tx))
    logs = [dict(**metadata, address=api.USDC, logIndex=hex(start+i), removed=False,
                 topics=[api.TRANSFER, hexword(20 if a > 0 else 30), hexword(30 if a > 0 else 20)],
                 data=hexword(abs(a)), blockTimestamp=block["timestamp"])
            for i,a in enumerate(amounts)]
    return block, dict(**metadata, status="0x1", logs=logs)


def charge(n, tx, ix, amount):
    return dict(order=n, tx=hexword(tx), log=ix, amount_atomic=str(amount),
                payer=hexword(20,40), payee=hexword(30,40))


def notice(n, tx, ix, amount):
    return dict(order=n, kind="wallet_transfer", tx=hexword(tx), log=ix, amount_atomic=str(amount))


def binding(order, event):
    return dict(order=order["order"], payment_tx=order["tx"], payment_log=order["log"],
                return_tx=event["tx"], return_log=event["log"], amount_atomic=event["amount_atomic"])


def data():
    a, x = transfer(10, 60, 0, 0, 700, 900)
    b, y = transfer(11, 61, 1, 7, -300, -400)
    c, z = transfer(11, 62, 2, 9, -200)
    b["positions"].update(c["positions"])
    left = dict(chain="0x2105", final=dict(number="0xc", hash=hexword(112), timestamp="0x18"),
                blocks=[a,b], receipts=[x,y,z])
    right = deepcopy(left)
    right["blocks"][1].pop("positions")
    right["blocks"][1]["transactions"] = [hexword(59), hexword(61), hexword(62)]
    right["receipts"].reverse()
    right["blocks"].reverse()
    orders = [charge(1,60,0,700), charge(2,60,1,900)]
    notices = [notice(1,61,7,300), notice(1,61,8,400), notice(2,62,9,200)]
    links = [binding(orders[e["order"]-1],e) for e in notices]
    return orders, notices, left, right, links


def test_offline_source_and_event_allocation():
    root = Path(__file__).resolve().parents[3]
    assert Path(api.__file__).read_bytes() == (root / "sdk/agentguild_refunds.py").read_bytes()
    orders, notices, left, right, links = data()
    before = deepcopy((orders, notices, left, right, links))
    res = api.compare(orders, notices, left, right, authenticated_links=links)
    assert before == (orders, notices, left, right, links)
    assert not any(res[k] for k in ("wallet_balance_known", "restores_budget",
                                     "authorizes_payment", "authorizes_retry", "closes_order"))
    assert res["linked_event_count"] == 3
    full, partial = res["orders"]
    assert full == {"order":1, "paid_atomic":"700", "linked_return_atomic":"700",
                    "unlinked_events":0, "coverage":"full", "notice_types":["wallet_transfer"],
                    "not_offset_in_batch_atomic":"0"}
    assert (partial["coverage"], partial["linked_return_atomic"],
            partial["not_offset_in_batch_atomic"]) == ("partial","200","700")
    assert all(value not in json.dumps(res) for value in
               [hexword(60), hexword(62), hexword(20,40), hexword(30,40)])
    for order in permutations(orders):
        for events in permutations(notices):
            for claims in permutations(links):
                assert api.compare(list(order)*8, list(events)*8, right, left,
                                   authenticated_links=list(claims)*8) == res


def test_trusted_links_are_separate_and_never_inferred_from_a_receipt():
    orders, notices, left, right, links = data()
    a, b = api.compare(orders, notices*8, left, right)["orders"]
    assert [(r["linked_return_atomic"],r["coverage"],r["unlinked_events"])
            for r in (a,b)] == [("0","none",2),("0","none",1)]
    c = api.compare(orders, notices, left, right, authenticated_links=[links[1]])["orders"][0]
    assert c["coverage"] == "partial" and c["linked_return_atomic"] == "400"
    assert c["unlinked_events"] == 1
    assert api.compare(orders, [], left, right)["orders"][1]["notice_types"] == []
    with pytest.raises(TypeError):
        api.compare(orders, notices, left, right, links)


@pytest.mark.parametrize("kind", api.NOTICES[:-1])
def test_seller_account_or_pending_wallet_does_not_reduce_debit(kind):
    orders, _, left, right, _ = data()
    entry = dict(order=1,kind=kind)
    out = api.compare(orders,[entry]*8,left,right)["orders"][0]
    assert out["notice_types"] == [kind] and out["linked_return_atomic"] == "0"
    assert out["not_offset_in_batch_atomic"] == out["paid_atomic"] and out["coverage"] == "none"
    with pytest.raises(ValueError):
        api.compare(orders,[dict(entry,amount_atomic="700")],left,right)


def test_unique_use_across_all_workers():
    orders, notes, left, right, links = data()
    for args in (
        (orders+[dict(orders[0],order=3)], notes, links),
        (orders+[dict(orders[0],log=1)], notes, links),
        (orders, notes+[dict(notes[0],order=2)], links),
        (orders, notes+[dict(notes[0],amount_atomic="2")], links),
        (orders, notes+[notice(1,60,0,700)], links),
        (orders, notes[:-1], links),
        (orders, notes, [dict(links[0],order=2)]),
        (orders, notes, [dict(links[0],payment_log=1)]),
        (orders, notes, [dict(links[0],return_log=8)]),
        (orders, notes, [dict(links[0],amount_atomic="301")]),
        (orders, notes, [dict(links[0],signature="unverified")]),
    ):
        with pytest.raises(ValueError, match="^invalid or conflicting refund evidence$"):
            api.compare(args[0],args[1],left,right,authenticated_links=args[2])
    notes[2]["order"] = 1
    links[2] = binding(orders[0],notes[2])
    with pytest.raises(ValueError):  # individually valid, aggregate exceeds payment
        api.compare(orders,notes,left,right,authenticated_links=links)


@pytest.mark.parametrize("path,value", [
    ("chain","0x1"), ("chain","0x02105"), ("final.number","0xa"),
    ("final.timestamp","0x16"), ("final.hash",hexword(991)),
    ("blocks.0.timestamp","0x13"), ("blocks.1.hash",hexword(910)),
    ("blocks.1.positions.1",hexword(62)), ("blocks.1.positions.1",hexword(88)),
    ("blocks.1.positions.3",hexword(60)), ("blocks.1.transactions",[]),
    ("receipts.0.status","0x0"), ("receipts.0.logs",[]), ("receipts.0.transactionIndex","0x2"),
    ("receipts.1.blockNumber","0xa"), ("receipts.1.logs.0.blockHash",hexword(888)),
    ("receipts.1.logs.0.transactionHash",hexword(888)), ("receipts.1.logs.0.logIndex","0x9"),
    ("receipts.1.logs.0.removed",0), ("receipts.1.logs.0.removed",True),
    ("receipts.1.logs.0.blockTimestamp","0x17"), ("receipts.1.logs.0.address",hexword(33,40)),
    ("receipts.1.logs.0.topics.0",hexword(33)), ("receipts.1.logs.0.topics.1",hexword(3)),
    ("receipts.1.logs.0.topics.2",hexword(1<<180)), ("receipts.1.logs.0.data",hexword(301)),
    ("receipts.1.logs.0.data","0x12c"), ("receipts.1.logs.1.data","0x00"),
    ("receipts.1.logs.1.logIndex","0xa"), ("receipts.2.logs.0.logIndex","0x6"),
])
def test_provider_disagreement_or_invalid_record_fails_closed(path,value):
    orders, notes, left, right, links = data()
    target = left
    keys = [int(k) if k.isdigit() and prev != "positions" else k
            for prev,k in zip([""]+path.split("."),path.split("."))]
    for part in keys[:-1]:
        target = target[part]
    target[keys[-1]] = value
    with pytest.raises(ValueError):
        api.compare(orders,notes,left,right,authenticated_links=links)


def test_unselected_log_mismatch_and_provider_checks():
    orders, notices, left, right, _ = data()
    with pytest.raises(ValueError):
        api.compare(orders, notices, left, left)
    right["receipts"][1]["logs"][1]["data"] = hexword(999)
    with pytest.raises(ValueError):
        api.compare(orders, notices[:1], left, right)
    ok = deepcopy(left)
    ok["final"] = dict(ok["final"], hash=hexword(234), number="0xf", timestamp="0x1e")
    assert api.compare(orders,notices,left,ok)["linked_event_count"] == 0


def test_cannot_attribute_prior_or_same_transaction_transfers():
    orders, _, left, _, _ = data()
    note = notice(1,63,0,10)
    block, tx = transfer(9,63,0,0,-10)
    left["blocks"].append(block)
    left["receipts"].append(tx)
    with pytest.raises(ValueError):
        api.compare(orders,[note],left,deepcopy(left))
    _, fake = transfer(10,60,0,2,-10)
    left["receipts"][0]["logs"].extend(fake["logs"])
    with pytest.raises(ValueError):
        api.compare(orders,[notice(1,60,2,10)],left,deepcopy(left))


@pytest.mark.parametrize("field,value", [
    ("order", True), ("order",0), ("order",33), ("order",1.0),
    ("amount_atomic","01"), ("amount_atomic","1.1"), ("amount_atomic",700),
    ("amount_atomic","0"), ("amount_atomic",str(2**256)), ("amount_atomic","700\n"),
    ("amount_atomic","７００"), ("payer",hexword(41,40)), ("payee",hexword(20,40)),
    ("log",False), ("log","0"), ("log",-1), ("tx",hexword(0)), ("tx","0x34"),
    ("receipt","ignored?"),
])
def test_rejects_noncanonical_or_conflicting_orders(field,value):
    orders, notes, left, right, _ = data()
    with pytest.raises(ValueError):
        api.compare([dict(orders[0],**{field:value})],notes[:1],left,right)


def test_bounded_rows_and_no_partial_result_on_error():
    orders, notes, left, right, links = data()
    for bad in ([], None, {}, orders*17):
        with pytest.raises(ValueError):
            api.compare(bad,notes,left,right)
    for bad in (notes*43,["x"],[dict(order=1,kind="credit")],[dict(notes[0],order=3)]):
        with pytest.raises(ValueError):
            api.compare(orders,bad,left,right)
    with pytest.raises(ValueError):
        api.compare(orders,notes,left,right,authenticated_links=links*43)
