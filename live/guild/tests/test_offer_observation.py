"""Negative controls for the local comparison, no network or payment methods."""
import base64
import importlib.util
import json
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[3]
MODULE = ROOT / "sdk" / "agentguild_offer.py"
VECTOR = ROOT / "verifiers" / "offers" / "same-price.json"
spec = importlib.util.spec_from_file_location("offers", MODULE)
offers = importlib.util.module_from_spec(spec)
spec.loader.exec_module(offers)


def data(name="before"):
    item = json.loads(VECTOR.read_bytes())[name]
    item["body"] = item.pop("body_utf8").encode()
    return item


def encode(doc):
    return json.dumps(doc, separators=(",", ":"), ensure_ascii=False).encode()


def update(fn, *, header=True, body=True):
    row = data()
    if header:
        h = json.loads(base64.b64decode(row["payment_required"][0]))
        fn(h)
        row["payment_required"] = [base64.b64encode(encode(h)).decode()]
    if body:
        b = json.loads(row["body"])
        fn(b)
        row["body"] = encode(b)
    return row


def inspect(row):
    out = offers.compare(data(), row)
    for flag in ("authorizes_payment", "authorizes_replay", "verifies_delivery"):
        assert out[flag] is False
    return out


def test_unchanged_gives_no_authority():
    out = inspect(data())
    assert out["state"] == "same_observations" and out["changed"] == []


def test_same_price_different_product():
    out = inspect(data("after"))
    assert out["state"] == "inspect_changes"
    assert out["changed"] == ["resource", "header_object", "decoded_header", "body"]
    assert (out["before"]["price_tuple_sha256"] == out["after"]["price_tuple_sha256"] ==
            "73f5eafbd11bb2c7353829c5a13149fb90cb608300e841058d399d972756f8f3")
    assert out["before"]["resource_sha256"] == "690b4a29754c54b45f618dda13be61552050785626cf03e8ecba4603c3453844"
    assert out["after"]["resource_sha256"] == "4e35ed62c7cccabff578a5ab13d57967e88f64bd7e9ef3899d9a4ae8d5d046a5"


@pytest.mark.parametrize("key,value", [
    ("network", "eip155:1"), ("asset", "0x" + "c" * 40), ("amount", "1001"),
    ("payTo", "0x" + "d" * 40)])
def test_only_header_sets_price(key, value):
    edit = lambda x: x["accepts"][0].update({key: value})
    out = inspect(update(edit, body=False))
    assert "price_tuple" in out["changed"]
    assert out["state"] == "inspect_sources"
    out = inspect(update(edit, header=False))
    assert "price_tuple" not in out["changed"]
    assert out["after"]["sources"] == ["different_body_accepts"]
    assert out["state"] == "inspect_sources"


@pytest.mark.parametrize("key,value", [
    ("amount", 1000), ("amount", 1.1), ("amount", "01"), ("amount", "0"), ("amount", True),
    ("amount", str(2**256)), ("maxAmountRequired", "3"), ("maxAmountRequired", None),
    ("maxTimeoutSeconds", 0), ("maxTimeoutSeconds", True), ("maxTimeoutSeconds", "1"),
    ("scheme", "upto"), ("network", ""), ("asset", "無"), ("payTo", " abc")])
def test_no_coercion(key, value):
    assert inspect(update(lambda x: x["accepts"][0].update({key: value})))["state"] == "insufficient_evidence"


def test_timeout_and_unprojected_changes():
    timeout = inspect(update(lambda x: x["accepts"][0].update(maxTimeoutSeconds=1)))
    assert "price_tuple" not in timeout["changed"] and "price_with_timeout" in timeout["changed"]
    out = inspect(update(lambda x: x["accepts"][0].update(extra={"requestId": "private-value"})))
    assert "header_object" in out["changed"] and "price_with_timeout" not in out["changed"]
    assert "private-value" not in json.dumps(out)


def test_version_flag_and_resource_conflicts():
    row = update(lambda x: x.update(x402Version=1), header=False)
    out = inspect(row)
    assert "body_version" in out["changed"]
    assert out["after"]["sources"] == ["different_body_version"]
    assert offers.compare(row, row)["state"] == "inspect_sources"
    changed = update(lambda x: x["resource"].update(url="https://example.invalid/another"))
    assert "request_resource_mismatch" in inspect(changed)["after"]["sources"]
    assert "different_body_resource" in inspect(data() | {"body": data("after")["body"]})["after"]["sources"]
    mismatch = update(lambda x: x.update(acceptsV2=[]), header=False)
    assert "different_body_acceptsV2" in inspect(mismatch)["after"]["sources"]


def test_schema_and_method_are_separate():
    row = update(lambda x: x["inputSchema"].update(additionalProperties=True), header=False)
    assert inspect(row)["changed"] == ["schemas", "body"]
    assert inspect(data() | {"method": "POST"})["changed"] == ["target"]


def test_do_not_collapse_repeats_or_row_order():
    def twice(x):
        x["accepts"] *= 2
    a = update(twice)
    assert inspect(a)["after"]["sources"] == ["repeated_price_tuple"]
    def distinct(x):
        x["accepts"].append(dict(x["accepts"][0], network="eip155:1"))
    def reverse(x):
        distinct(x)
        x["accepts"].reverse()
    change = offers.compare(update(distinct), update(reverse))
    assert change["changed"] == ["header_object", "decoded_header", "body"]


@pytest.mark.parametrize("bad", [
    {"method": ""}, {"status": 200}, {"method": "get"}, {"status": "402"},
    {"url": "http://invalid.invalid/"}, {"url": "https://key@invalid.invalid/"},
    {"url": "https://x.invalid/#"}, {"url": "https://x.invalid:0/"},
    {"body": b'{"same":1,"same":2}'}, {"body": b'{"n":NaN}'}, {"body": b'{"n":Infinity}'},
    {"body": b'["unsupported"]'}, {"body": b'{"x402Version":null}'}, {"body": b"\xff"},
    {"body": b"{}" + b" " * 524288}, {"body": b'{"key":' + b'['*40 + b']'*40 + b'}'},
    {"payment_required": []}, {"payment_required": ["not base64"]}, {"payment_required": [None]},
    {"payment_required": ["e30="]}, {"payment_required": data()["payment_required"]*2},
    {"unrelated": 0}
])
def test_malformed_inputs(bad):
    out = inspect(data() | bad)
    assert out["state"] == "insufficient_evidence"
    assert "before" not in out and "after" not in out


def test_header_required_body_optional():
    row = data() | {"body": b""}
    assert inspect(row)["after"]["schemas_sha256"] is None
    assert inspect(row | {"payment_required": []})["state"] == "insufficient_evidence"
    for version in [1, "2", 2.0, None]:
        assert inspect(update(lambda x: x.update(x402Version=version)))["state"] == "insufficient_evidence"


def test_extra_decimal_values_preserve_spelling():
    def patch(value):
        return data() | {"body": b'{"inputSchema":{"example":' + value + b'}}'}
    a = patch(b"0.1")
    for v in (b'"0.1"', b'0.10000000000000001', b'0.10'):
        assert "schemas" in offers.compare(a, patch(v))["changed"]
    assert inspect(patch(b"1"*129))["state"] == "insufficient_evidence"


def test_cli_and_no_raw_output():
    for source in [VECTOR.read_bytes(), b'{"secret":"redacted"}', b'X'*1600000]:
        res = subprocess.run([sys.executable, "-I", str(MODULE)], input=source,
                             capture_output=True, check=False, timeout=8)
        out = json.loads(res.stdout)
        assert b"redacted" not in res.stdout and b"invalid/block" not in res.stdout
        assert out["authorizes_replay"] is out["authorizes_payment"] is False
        assert not res.stderr
        if source.startswith(b'{\n  "before"'):
            assert out == inspect(data("after")) and res.returncode == 0
        else:
            assert out["state"] == "insufficient_evidence" and res.returncode == 1


def test_two_local_guild_challenges_pay_same_price_for_different_filters(monkeypatch):
    from app import payments, x402
    monkeypatch.setenv("GUILD_X402_ENABLED", "1")
    monkeypatch.setenv("GUILD_X402_PAY_TO", "0x" + "11" * 20)
    monkeypatch.setenv("GUILD_PUBLIC_HOST", "https://example.invalid")

    def generated(cutoff):
        request = payments.flags_request(cutoff)
        model = x402.payment_required_model(request, request.cost)
        body = x402.payment_required_body(request, request.cost, model=model)
        return dict(status=402, method="GET", url=body["resource"]["url"],
                    payment_required=[x402.payment_required_header_value(model)], body=encode(body))

    a, b = generated(0.4), generated(0.7)
    report = offers.compare(a, b)
    assert report["state"] == "inspect_changes"
    assert {"target", "resource"}.issubset(report["changed"])
    assert "price_tuple" not in report["changed"]
    assert report["before"]["price_tuple_sha256"] == report["after"]["price_tuple_sha256"]
    stale = offers.compare(a, b | {"url": a["url"]})
    assert stale["state"] == "inspect_sources"
    assert stale["after"]["sources"] == ["request_resource_mismatch"]
