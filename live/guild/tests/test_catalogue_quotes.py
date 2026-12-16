"""A directory can compare a paid GET without running the buyer workflow."""
import base64
from dataclasses import replace
import json
import re

import pytest
from fastapi.testclient import TestClient

from app import main, mpp, payments, state, watchlist, x402
from app.store import Store
from tests.test_watchlist_evidence import ring


PROBE = {"X-Agent-Guild-Discovery-Probe": "manifest"}


@pytest.fixture()
def shop(tmp_path, monkeypatch):
    monkeypatch.setenv("GUILD_X402_ENABLED", "1")
    monkeypatch.setenv("GUILD_BILLING_ENFORCED", "1")
    monkeypatch.setenv("GUILD_X402_NETWORK", "eip155:8453")
    monkeypatch.setenv("GUILD_X402_PAY_TO", "0x" + "11" * 20)
    monkeypatch.setenv("GUILD_MPP_ENABLED", "1")
    monkeypatch.setenv("GUILD_MPP_SECRET", "catalogue-unit-test-secret-" * 2)
    monkeypatch.setenv("GUILD_STORE_PATH", str(tmp_path / "catalogue.sqlite3"))
    db = Store(path=str(tmp_path / "catalogue.json"))
    for module in (main, state):
        monkeypatch.setattr(module, "store", db)
    db.register_agent("test supplier", ["fact-check"], {})
    ring(db)
    client = TestClient(main.app)
    document = client.get("/.well-known/x402").json()
    preview = client.get("/flags/preview").json()
    paths = [url.removeprefix(x402.public_host()) for url in document["resources"]]
    paths.append(preview["evidence_url"])
    assert len(paths) == len(set(paths)) == 6 and all(p.startswith("/") for p in paths)
    return client, db, paths


def required(r):
    assert r.status_code == 402
    return json.loads(base64.b64decode(r.headers["PAYMENT-REQUIRED"], validate=True))


def challenge(r):
    header = r.headers["WWW-Authenticate"]
    assert header.startswith("Payment ")
    return dict(re.findall(r'(\w+)="([^"]*)"', header))


def test_all_six_exact_get_prices_and_fresh_purchase_boundary(shop):
    client, db, paths = shop
    spec = client.get("/.well-known/x402").json()["price_discovery"]
    assert spec["method"] == "HEAD" and spec["quoted_method"] == "GET"
    assert not spec["credentials"] and not spec["executes"] and not spec["authorizes_payment"]
    for path in paths:
        h = client.head(path, headers=PROBE)
        g = client.get(path, headers=PROBE)
        assert h.content == b"" and "content-length" not in h.headers
        assert h.headers["Cache-Control"] == "no-store"
        assert h.headers[main.DISCOVERY_PROBE_HEADER] == "non-attributed"
        assert "PAYMENT-RESPONSE" not in h.headers
        head, get = required(h), required(g)
        assert head["x402Version"] == get["x402Version"] == 2
        assert head["accepts"] == get["accepts"] and len(head["accepts"]) == 1
        assert head["resource"] == get["resource"]
        assert head["resource"]["url"] == x402.public_host() + path
        assert head["extensions"]["bazaar"] == get["extensions"]["bazaar"]
        assert head["extensions"]["bazaar"]["info"]["input"]["method"] == "GET"
        flags = head
        for key in spec["flags_pointer"].strip("/").split("/"):
            flags = flags[key]
        assert flags == {"discovery_only": True, "executable": False}
        assert head["error"].startswith("discovery_only:")
        assert "agent-guild-discovery" not in get["extensions"]
        assert challenge(h)["request"] == challenge(g)["request"]
        assert challenge(h)["opaque"] != challenge(g)["opaque"]
    assert not db.x402_payment_ids


def test_head_native_quote_is_bound_to_head_only(shop):
    client, _, _ = shop
    preq = payments.flags_request()
    h = client.head("/flags")
    ch = challenge(h)
    opaque = json.loads(mpp._b64url_decode(ch["opaque"]))
    assert opaque == {"route": "HEAD /flags",
                      "request_hash": replace(preq, method="HEAD").request_hash}
    echo = "Payment " + mpp._b64url(json.dumps({"challenge": ch}).encode())
    with pytest.raises(mpp.MppError, match="different request"):
        mpp.credential_to_payment(echo, preq, preq.cost)


@pytest.mark.parametrize("headers", [
    {}, PROBE, {"PAYMENT-SIGNATURE": "ignored"}, {"X-Payment": "ignored"},
    {"Authorization": "Payment ignored"}, {"X-API-Key": "fixture"},
    {"X-API-Key": "fixture", "Authorization": "Payment ignored",
     "PAYMENT-SIGNATURE": "ignored", **PROBE},
])
def test_head_never_authorizes_executes_or_records(shop, monkeypatch, headers):
    client, db, paths = shop
    account = db.create_account()
    key, before = account["key"], account["balance"]
    headers = dict(headers)
    if "X-API-Key" in headers:
        headers["X-API-Key"] = key
    events = list(db.events)

    def forbidden(*args, **kwargs):
        raise AssertionError("discovery triggered a purchase, delivery or demand")

    for module, name in (
        (payments, "authorize"), (payments, "prepare_issuance"),
        (payments, "recover_completed"), (payments, "settle_x402"),
        (main, "_record_http_demand"), (main, "_record_paid_offer"),
        (main, "meter"), (main.deepcheck, "deep_preflight"),
        (watchlist, "buyer_listing"), (watchlist, "issue"),
        (db, "signed_decision"), (db, "check"),
    ):
        monkeypatch.setattr(module, name, forbidden)
    for path in paths:
        r = client.head(path, headers=headers)
        assert required(r)["extensions"]["agent-guild-discovery"]["info"]["discovery_only"]
        assert "PAYMENT-RESPONSE" not in r.headers
    assert db.get_account(key)["balance"] == before
    assert list(db.events) == events and not db.x402_payment_ids


def test_price_of_absent_or_filtered_results_is_zero(shop):
    client, db, _ = shop
    for query in ["capability=absent", "capability=fact-check&min_trust=100"]:
        path = "/search?" + query
        for r in (client.head(path), client.get(path, headers=PROBE)):
            assert r.status_code == 200 and r.headers["X-Guild-Cost"] == "0"
            assert "PAYMENT-REQUIRED" not in r.headers and "WWW-Authenticate" not in r.headers
    assert not any(e["type"] in {"capability_demand", "search_empty"} for e in db.events)


def test_stale_version_and_unavailable_preview_are_not_offers(shop):
    client, db, paths = shop
    stale = "/flags/evidence?version=we1_" + "0" * 64
    for agent in db.agents.values():
        agent["first_party"] = True
    for path in (stale, paths[-1]):
        for r in (client.head(path), client.get(path)):
            assert r.status_code == 409 and "PAYMENT-REQUIRED" not in r.headers


@pytest.mark.parametrize("path", [
    "/flags?min_suspicion=-1", "/flags?extra=1",
    "/flags?min_suspicion=0&min_suspicion=1", "/flags/evidence?version=old",
    "/check?capability=two%20words", "/check?capability=ok&signed=0&signed=1",
    "/search?capability=absent&limit=2&limit=3", "/search?capability=two%20words",
    "/search?capability=word&limit=201", "/search?capability=word&min_trust=101",
    "/search", "/preflight/deep?url=", "/preflight/deep",
])
def test_invalid_or_ambiguous_inputs_do_not_get_a_price(shop, path):
    client, _, _ = shop
    r = client.head(path)
    assert r.status_code == 422
    assert not {"payment-required", "www-authenticate"} & set(r.headers)


def test_no_false_demand_without_hiding_an_ordinary_query(shop):
    client, db, _ = shop
    path = "/check?capability=distinct-test"
    assert client.head(path).status_code == 402
    assert client.get(path, headers=PROBE).status_code == 402
    assert client.get("/search?capability=fact-check", headers=PROBE).status_code == 402
    assert client.get("/check?capability=two%20words", headers=PROBE).status_code == 422
    assert not any(e["type"] == "capability_demand" for e in db.events)
    r = client.get(path)
    assert r.status_code == 402 and "no_supply" in r.json()["detail"]
    assert [e["capability"] for e in db.events if e["type"] == "capability_demand"] == ["distinct-test"]


def test_manifest_header_never_overrides_caller_credentials(shop):
    client, db, _ = shop
    for i, key in enumerate(("X-API-Key", "Authorization", "PAYMENT-SIGNATURE",
                            "X-Payment", main.callerproof.HTTP_HEADER)):
        cap = "ordinary-" + str(i)
        r = client.get("/check?capability=" + cap, headers={**PROBE, key: "test-only"})
        assert main.DISCOVERY_PROBE_HEADER not in r.headers
        assert any(e["type"] == "capability_demand" and e["capability"] == cap for e in db.events)


def test_no_charge_under_free_config_and_no_mpp_when_disabled(shop, monkeypatch):
    client, _, paths = shop
    monkeypatch.setenv("GUILD_MPP_ENABLED", "0")
    for path in paths:
        r = client.head(path)
        assert r.status_code == 402 and "WWW-Authenticate" not in r.headers
        assert r.headers["Cache-Control"] == "no-store"
    monkeypatch.setenv("GUILD_BILLING_ENFORCED", "0")
    for path in paths:
        r = client.head(path)
        assert r.status_code == 200 and "PAYMENT-REQUIRED" not in r.headers
        assert r.headers["X-Guild-Cost"] == "0"


def test_missing_quote_cannot_silently_become_purchasable(shop, monkeypatch):
    client, _, _ = shop

    def unavailable(self):
        raise RuntimeError("unavailable")

    monkeypatch.setattr(payments.PaymentChallenge, "header_value", unavailable)
    r = client.head("/flags")
    assert r.status_code == 503 and "WWW-Authenticate" not in r.headers
