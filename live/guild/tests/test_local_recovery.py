"""No network or credentials. Test the standalone SDK as a buyer imports it."""
import importlib.util
import io
import json
from pathlib import Path
import sys

import pytest

path = Path(__file__).resolve().parents[3] / "sdk" / "agentguild_recovery.py"
spec = importlib.util.spec_from_file_location("local_recovery", path)
sdk = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sdk)
ENTRY = {"payer": "0x" + "aB" * 20, "nonce": "0x" + "cd" * 32, "validBefore": "100"}
OTHER = {**ENTRY, "nonce": "0x" + "ee" * 32}
ZERO, ONE = "0x" + "0" * 64, "0x" + "0" * 63 + "1"
FINAL = {"hash": "0x" + "ab" * 32, "number": "0x20", "timestamp": "0x65"}
LATEST = {"hash": "0x" + "cd" * 32, "number": "0x25", "timestamp": "0x80"}


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.delenv("GUILD_X402_BASE_RPC", raising=False)
    monkeypatch.setattr(sdk.http.client, "HTTPSConnection",
                        lambda *a, **kw: pytest.fail("unexpected connection"))


def fake(*states, final=FINAL, head=LATEST, chain="0x2105"):
    responses = iter(states)
    calls = []

    def rpc(method, params):
        calls.append((method, params))
        if method == "eth_chainId":
            return chain
        if method == "eth_getBlockByNumber":
            return {"latest": head, "finalized": final}[params[0]]
        if method != "eth_call":
            pytest.fail("unexpected method")
        state = next(responses)
        if isinstance(state, Exception):
            raise state
        return state

    rpc.calls = calls
    return rpc


@pytest.mark.parametrize("states,deadline,expected", [
    ((ONE, ONE), 99, "consumed_finalized"),  # no tx hash and possibly cancelled
    ((ZERO, ONE), 120, "consumed_pending"),
    ((ONE, ZERO), 99, "conflict"),
    ((ZERO, ZERO), 100, "unused_after_expiry"),
    ((ZERO, ZERO), 101, "unused_pending"),  # equality is insufficient
    ((ZERO, ZERO), 102, "unused_pending"),  # latest past expiry, final behind
    ((ZERO, ZERO), 200, "unused_pending"),
])
def test_observations_without_transaction_hash(states, deadline, expected):
    rpc = fake(*states)
    result = sdk.check_authorization({**ENTRY, "validBefore": deadline}, rpc)
    assert result["status"] == expected
    assert result["payment_proven"] is result["delivery_proven"] is result["authorizes_payment"] is False
    assert "transaction" not in result
    assert rpc.calls[:3] == [("eth_chainId", []),
                             ("eth_getBlockByNumber", ["finalized", False]),
                             ("eth_getBlockByNumber", ["latest", False])]
    assert len(rpc.calls) == 5
    for call, block in zip(rpc.calls[3:], (FINAL, LATEST)):
        assert call == ("eth_call", [
            {"to": "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913",
             "data": "0xe94a0102" + "0" * 24 + "ab" * 20 + "cd" * 32},
            {"blockHash": block["hash"], "requireCanonical": True}])
    assert ENTRY["payer"] not in json.dumps(result)


@pytest.mark.parametrize("invalid", [None, "", "0x0", "0x01", 1, True, ZERO + "0",
                                      ZERO[:-1] + "2", TimeoutError("RPC_TOKEN")])
def test_malformed_state_fails_closed(invalid):
    result = sdk.check_authorization(ENTRY, fake(ZERO, invalid))
    assert result["status"] == "unknown" and "RPC_TOKEN" not in json.dumps(result)


@pytest.mark.parametrize("kwargs, expected", [
    ({"chain": "0x1"}, "unknown"), ({"chain": "0x02105"}, "unknown"),
    ({"head": None}, "unknown"), ({"final": {"number": "0x1", "timestamp": "0x65"}}, "unknown"),
    ({"head": {**LATEST, "hash": ZERO}}, "unknown"),
    ({"final": {**FINAL, "timestamp": 101}}, "unknown"),
    ({"final": {**FINAL, "number": "0x28"}}, "conflict"),
    ({"head": {**LATEST, "timestamp": "0x65"}}, "conflict"),
    ({"head": {**LATEST, "hash": FINAL["hash"]}}, "conflict"),
])
def test_unreliable_blocks(kwargs, expected):
    rpc = fake(**kwargs)
    assert sdk.check_authorization(ENTRY, rpc)["status"] == expected
    assert all(method != "eth_call" for method, _ in rpc.calls)


def test_incompatible_states_at_same_block():
    rpc = fake(ZERO, ONE, head=FINAL)
    assert sdk.check_authorization(ENTRY, rpc)["status"] == "conflict"


@pytest.mark.parametrize("invalid", [
    [], [ENTRY] * 21, [ENTRY, {**ENTRY, "validBefore": 200}], [ENTRY, None],
    [ENTRY, {**OTHER, "signature": "secret"}], [{**ENTRY, "private_key": "secret"}],
    [{**ENTRY, "payer": "0x" + "0" * 40}], [{**ENTRY, "nonce": "0xab"}],
    *[[{**ENTRY, "validBefore": d}] for d in [True, 0, "0001", 1.1, "-1", 2**256]],
])
def test_reject_whole_invalid_batch_before_rpc(invalid):
    rpc = fake()
    with pytest.raises(ValueError):
        sdk.check_authorizations(invalid, rpc)
    assert rpc.calls == []


def cli(monkeypatch, capsys, raw, *arguments):
    monkeypatch.setattr(sys, "argv", ["agentguild_recovery.py", *arguments])
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(raw)))
    code = sdk.main()
    return code, json.loads(capsys.readouterr().out)


def test_batch_and_single_cli(monkeypatch, capsys):
    rpc = fake(ZERO, ZERO, TimeoutError("secret"), ZERO, ONE)
    monkeypatch.setattr(sdk, "_rpc", rpc)
    code, data = cli(monkeypatch, capsys, json.dumps(ENTRY).encode())
    assert code == 0 and data["status"] == "unused_after_expiry"
    code, data = cli(monkeypatch, capsys, json.dumps([ENTRY, OTHER]).encode())
    assert code == 1 and [x["status"] for x in data] == ["unknown", "consumed_pending"]
    assert "secret" not in json.dumps(data)
    entries = [{**ENTRY, "nonce": f"0x{i:064x}"} for i in range(20)]
    rpc = fake(*([ONE] * 40))
    monkeypatch.setattr(sdk, "_rpc", rpc)
    code, data = cli(monkeypatch, capsys, json.dumps(entries).encode())
    assert code == 0 and len(data) == 20 and len(rpc.calls) == 43


@pytest.mark.parametrize("raw", [b'{"payer":"secret","payer":"other"}', b'{"x":NaN}',
                                 b'{"signature":"secret"}', b" " * 16385, b"\xff", b"[", b"null"])
def test_cli_bad_input(monkeypatch, capsys, raw):
    code, result = cli(monkeypatch, capsys, raw)
    assert code == 2 and result["reason"] == "invalid_input"
    assert "secret" not in json.dumps(result)


def test_rpc_requires_explicit_https(monkeypatch):
    for url in ("", "http://rpc.invalid", "https://me:secret@rpc.invalid"):
        monkeypatch.setenv("GUILD_X402_BASE_RPC", url)
        result = sdk.check_authorization(ENTRY)
        assert result["status"] == "unknown"


def test_rpc_envelope_and_no_redirects(monkeypatch):
    monkeypatch.setenv("GUILD_X402_BASE_RPC", "https://node.invalid:8443/read")
    replies = iter([(200, b'{"jsonrpc":"2.0","id":1,"result":"0x2105"}'),
                    (200, b'{"jsonrpc":"2.0","id":true,"result":"0x2105"}'),
                    (200, b'{"jsonrpc":"2.0","id":1,"id":1,"result":"0x2105"}'),
                    (200, b'{"jsonrpc":"2.0","id":1,"error":{},"result":"0x2105"}'),
                    (302, b"redirect")])

    class MockConnection:
        def __init__(self, host, port, timeout):
            assert (host, port) == ("node.invalid", 8443)

        def request(self, method, path, data, headers):
            assert (method, path) == ("POST", "/read")
            assert json.loads(data)["method"] == "eth_chainId"

        def getresponse(self):
            self.status, self.value = next(replies)
            return self

        def read(self, limit):
            return self.value[:limit]

        def close(self):
            pass

    monkeypatch.setattr(sdk.http.client, "HTTPSConnection", MockConnection)
    assert sdk._rpc("eth_chainId", []) == "0x2105"
    for _ in range(4):
        with pytest.raises(ValueError):
            sdk._rpc("eth_chainId", [])


LOOKUP = {"payer": ENTRY["payer"], "nonce": ENTRY["nonce"], "payee": "0x" + "12"*20,
          "amount_atomic": "5000", "from_block": 20, "to_block": 35}
TX = "0x" + "77"*32
BLOCK = "0x" + "33"*32
SENDER = "0x" + "0"*24 + "ab"*20
TO = "0x" + "0"*24 + "12"*20


def locator():
    from copy import deepcopy
    coords = {"transactionHash": TX, "transactionIndex": "0x0", "blockHash": BLOCK,
              "blockNumber": "0x1f"}
    auth = {**coords, "address":sdk.USDC, "removed":False, "data":"0x",
            "topics":[sdk.USED, SENDER, ENTRY["nonce"]], "logIndex":"0x0"}
    transfer = {**auth, "topics":[sdk.TRANSFER, SENDER, TO],
                "data":f"0x{5000:064x}", "logIndex":"0x1"}
    calls = []
    values = {"chain":"0x2105", "final":dict(FINAL), "hits":[deepcopy(auth)],
              "block":{"hash":BLOCK,"number":"0x1f","transactions":[TX]},
              "receipt":{**coords, "status":"0x1", "logs":[auth, transfer]}}

    def rpc(method, params):
        calls.append((method,params))
        if method == "eth_getBlockByNumber":
            return values["final" if params[0]=="finalized" else "block"]
        key = {"eth_chainId":"chain","eth_getLogs":"hits","eth_getTransactionReceipt":"receipt"}[method]
        return values[key]
    return values, rpc, calls


def test_locator_requires_canonical_adjacent_events_and_hides_terms(monkeypatch, capsys):
    from eth_utils import keccak
    for event, name in [(sdk.USED, "AuthorizationUsed(address,bytes32)"),
                        (sdk.CANCELED, "AuthorizationCanceled(address,bytes32)"),
                        (sdk.TRANSFER, "Transfer(address,address,uint256)")]:
        assert event == "0x" + keccak(text=name).hex()
    _, rpc, calls = locator()
    out = sdk.locate_transfer(LOOKUP,rpc)
    assert out["status"]=="matched_finalized_transfer" and out["transaction"]==TX
    assert out["block_number"]==31 and out["transfer_log_index"]==1
    assert out["authorizes_replay"] is out["authorizes_payment"] is out["delivery_proven"] is False
    assert calls == [("eth_chainId", []), ("eth_getBlockByNumber", ["finalized",False]),
                     ("eth_getLogs",[dict(address=sdk.USDC, fromBlock="0x14", toBlock="0x20",
                                           topics=[[sdk.USED,sdk.CANCELED], SENDER, ENTRY["nonce"]])]),
                     ("eth_getTransactionReceipt",[TX]), ("eth_getBlockByNumber",["0x1f",False])]
    assert LOOKUP["payee"] not in json.dumps(calls) and "5000" not in json.dumps(calls)
    assert all(LOOKUP[k].lower() not in json.dumps(out).lower() for k in ("payer","nonce","payee"))
    monkeypatch.setattr(sdk, "_rpc", rpc)
    assert cli(monkeypatch,capsys,json.dumps(LOOKUP).encode(),"--locate") == (0,out)
    assert cli(monkeypatch,capsys,json.dumps(LOOKUP).encode())[0]==2
    assert cli(monkeypatch,capsys,b"[]","--locate")[0]==2


def test_cancellation_does_not_show_a_transfer():
    values, rpc, _ = locator()
    auth = values["hits"][0]
    auth["topics"][0] = sdk.CANCELED
    logs = values["receipt"]["logs"]
    logs[0] = auth
    assert sdk.locate_transfer(LOOKUP,rpc)["status"]=="conflict"
    logs.pop()
    out = sdk.locate_transfer(LOOKUP,rpc)
    assert out["status"]=="cancellation_observed" and "transfer_log_index" not in out
    assert not out["payment_proven"] and not out["authorizes_payment"]


@pytest.mark.parametrize("change",[
    {"nonce":"0x1"}, {"payee":"0x"+"00"*20}, {"payer":TO}, {"payee":ENTRY["payer"].lower()},
    {"amount_atomic":"010"}, {"amount_atomic":"1.0"}, {"amount_atomic":"0"},
    {"amount_atomic":True}, {"amount_atomic":1}, {"amount_atomic":str(2**256)},
    {"from_block":0}, {"from_block":True}, {"from_block":36}, {"to_block":1820},
    {"to_block":"20"}, {"transaction":TX}, {"signature":"secret"}, {"rpc":"https://example.org"}])
def test_invalid_locator_input_never_uses_rpc(change):
    _,rpc,calls = locator()
    with pytest.raises(ValueError):
        sdk.locate_transfer(dict(LOOKUP,**change),rpc)
    assert not calls


@pytest.mark.parametrize("path,value",[
    (("chain",),"0x1"), (("hits",),[]), (("hits",),[{},{}]), (("hits",),None),
    (("hits",0,"removed"),True), (("hits",0,"topics",0),sdk.TRANSFER),
    (("hits",0,"topics",1),TO), (("hits",0,"topics",2),ZERO),
    (("hits",0,"address"),LOOKUP["payee"]), (("hits",0,"blockNumber"),"0x21"),
    (("hits",0,"transactionHash"),ZERO), (("hits",0,"data"),"0x0"),
    (("receipt",),None), (("receipt","status"),1), (("receipt","status"),"0x0"),
    (("receipt","blockHash"),TX), (("receipt","transactionHash"),BLOCK),
    (("receipt","logs"),[]), (("receipt","logs",0,"topics",2),ZERO),
    (("receipt","logs",1,"removed"),True), (("receipt","logs",1,"logIndex"),"0x2"),
    (("receipt","logs",1,"topics",0),sdk.USED), (("receipt","logs",1,"topics",1),TO),
    (("receipt","logs",1,"topics",2),SENDER), (("receipt","logs",1,"address"),LOOKUP["payee"]),
    (("receipt","logs",1,"data"),ONE), (("receipt","logs",1,"blockHash"),TX),
    (("receipt","logs",1,"transactionIndex"),"0x1"), (("receipt","logs",1,"blockNumber"),"0x1e"),
    (("block","number"),"0x1d"), (("block","transactions"),[]), (("block","transactions",0),BLOCK),
    (("block","hash"),TX), (("final","number"),"0x1f"), (("final","number"),"0x10")])
def test_locator_holds_on_absence_ambiguity_or_mismatch(path,value):
    data,rpc,_ = locator()
    for key in path[:-1]:
        data = data[key]
    data[path[-1]] = value
    out = sdk.locate_transfer(LOOKUP,rpc)
    assert out["status"] in ("unknown","conflict") and "transaction" not in out
    assert out["authorizes_replay"] is out["authorizes_payment"] is out["payment_proven"] is False


def test_locator_rejects_other_usdc_logs_and_sanitizes_provider_errors(monkeypatch,capsys):
    values,rpc,_ = locator()
    logs = values["receipt"]["logs"]
    logs.append(dict(logs[1], logIndex="0x2"))
    assert sdk.locate_transfer(LOOKUP,rpc)["status"] == "conflict"
    def broken(*args):
        raise TimeoutError("secret")
    monkeypatch.setattr(sdk,"_rpc",broken)
    code, value = cli(monkeypatch,capsys,json.dumps(LOOKUP).encode(),"--locate")
    assert code == 1 and value["status"] == "unknown" and "secret" not in json.dumps(value)
