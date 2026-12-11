"""The x402 quote must describe the selected flag view before a buyer pays."""
import base64
import hashlib
import json

import pytest
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator
from x402.extensions.bazaar import (
    validate_discovery_extension,
    validate_discovery_extension_spec,
)

from app import crypto, main, payments, state, x402
from app.collusion import Flag
from app.store import Store


def _check_snapshot(snapshot, threshold):
    assert snapshot["min_suspicion"] == str(threshold)
    assert snapshot["count"] == len(snapshot["flagged"])
    assert all(row["suspicion"] >= threshold for row in snapshot["flagged"])
    payload = {key: snapshot[key] for key in ("min_suspicion", "flagged")}
    digest = hashlib.sha256(crypto.canonicalize_jcs(payload).encode()).hexdigest()
    assert snapshot["watchlist_id"] == "wl1_" + digest


@pytest.fixture()
def flag_client(monkeypatch, tmp_path):
    monkeypatch.setenv("GUILD_BILLING_ENFORCED", "1")
    monkeypatch.setenv("GUILD_X402_ENABLED", "1")
    monkeypatch.setenv("GUILD_X402_NETWORK", x402.DEFAULT_NETWORK)
    monkeypatch.setenv("GUILD_X402_PAY_TO", "0x" + "11" * 20)
    store = Store(path=str(tmp_path / "guild.json"))
    monkeypatch.setattr(main, "store", store)
    monkeypatch.setattr(state, "store", store)
    agent_id = "fixture-agent"
    store.agents[agent_id] = {"name": "Fixture Agent"}
    store.attestations.append({"issuer_id": "reviewer", "subject_id": agent_id,
                               "verified": True})
    flag = Flag(agent_id, suspicion=0.8, reasons=["fixture reason"], cluster_id=2)
    monkeypatch.setattr(store, "flags", lambda: {agent_id: flag})
    return TestClient(main.app), flag


@pytest.mark.parametrize("threshold", [None, 0.0, 0.4, 1.0])
def test_flag_quote_matches_http_result(flag_client, threshold):
    client, flag = flag_client
    agent_id = flag.agent_id
    preq = (payments.agent_flags_request(agent_id) if threshold is None
            else payments.flags_request(threshold))
    quote = client.get(preq.path, params=dict(preq.query))
    assert quote.status_code == 402
    challenge = json.loads(base64.b64decode(quote.headers[x402.PAYMENT_REQUIRED_HEADER]))
    assert challenge["resource"]["url"] == preq.resource_url
    assert int(challenge["accepts"][0]["amount"]) == preq.cost * x402.ATOMIC_PER_CREDIT
    extension = challenge["extensions"]["bazaar"]
    assert validate_discovery_extension(extension).valid
    assert validate_discovery_extension_spec(extension).valid
    output = extension["info"]["output"]
    example = output["example"]
    assert "fixture reason" not in str(example)
    assert agent_id not in str(example)
    validator = Draft202012Validator(output["schema"])
    validator.validate(example)
    assert not validator.is_valid({"suspicion": 0.02, "flags": []})

    # Exercise the real result handler with local evaluation credits only.
    key = client.post("/billing/trial").json()["key"]
    response = client.get(preq.path, params=dict(preq.query), headers={"X-API-Key": key})
    assert response.status_code == 200
    result = response.json()
    validator.validate(result)
    if threshold is None:
        assert result["agent_id"] == agent_id
        assert result["cluster_id"] == 2 and example["cluster_id"] is None
        assert "flagged" not in example
    else:
        _check_snapshot(example, threshold)
        _check_snapshot(result, threshold)
        assert result["count"] == int(threshold <= flag.suspicion)
        assert "suspicion" not in example


def test_unknown_fraud_route_does_not_inherit_a_flag_contract():
    request = payments.PaidRequest("fraud_check", "GET", "/future-flags")
    output = x402.bazaar_extension(request)["info"]["output"]
    assert output == {"type": "json", "example": {}}


def test_signed_watchlist_bazaar_requires_a_version_and_signed_document():
    version = "we1_" + "ba" * 32
    preq = payments.signed_watchlist_request(version)
    assert preq.resource_url == x402.public_host() + "/flags/evidence?version=" + version
    assert {"watchlist", "signed-proof"} <= set(x402.resource_info(preq).tags)
    extension = x402.bazaar_extension(preq)
    assert validate_discovery_extension(extension).valid
    assert validate_discovery_extension_spec(extension).valid
    info = extension["info"]
    assert info["input"]["queryParams"] == {"version": version}
    request_validator = Draft202012Validator(extension["schema"])
    request_validator.validate(info)
    for params in ({}, {"version": "wl1_" + "ab" * 32}, {"version": "we1_invalid"}):
        assert not request_validator.is_valid(
            {"input": {**info["input"], "queryParams": params}})
    output = info["output"]
    validator = Draft202012Validator(output["schema"])
    validator.validate(output["example"])
    assert not validator.is_valid({"document": output["example"]["document"]})
    assert output["example"]["document"]["contract"] == "AGWL-1/1.0"
    assert output["example"]["document"]["min_suspicion"] == "0.4"


def test_preview_to_quote_to_signed_result_matches_advertised_schema(flag_client):
    client, _ = flag_client
    listing = client.get("/.well-known/x402").json()["version_bound_products"][
        "signed_watchlist"]
    preview = client.get(listing["preview"]["url"]).json()
    version = preview[listing["version_json_pointer"].removeprefix("/")]
    assert version
    url = listing["quote"]["url_template"].format(version=version)
    assert url == x402.public_host() + preview["evidence_url"]
    quote = client.get(url)
    assert quote.status_code == 402
    challenge = json.loads(base64.b64decode(quote.headers[x402.PAYMENT_REQUIRED_HEADER]))
    assert challenge["resource"]["url"] == url
    assert int(challenge["accepts"][0]["amount"]) == (
        preview["signed"]["cost_credits"] * x402.ATOMIC_PER_CREDIT)
    info = challenge["extensions"]["bazaar"]["info"]
    assert info["input"]["queryParams"]["version"] == version
    key = client.post("/billing/trial").json()["key"]
    response = client.get(url, headers={"X-API-Key": key})
    assert response.status_code == 200
    result = response.json()
    Draft202012Validator(info["output"]["schema"]).validate(result)
    assert result["document"]["version"] == version
