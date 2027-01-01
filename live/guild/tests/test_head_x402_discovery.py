"""HEAD registry probes quote paid GET trust checks without execution."""

import base64
import json
import uuid

import pytest
from fastapi.testclient import TestClient

from app import payments, x402
from app.state import store


PAY_TO = "0x" + "11" * 20


@pytest.fixture(autouse=True)
def _enforced(monkeypatch):
    monkeypatch.setenv("GUILD_X402_ENABLED", "1")
    monkeypatch.setenv("GUILD_X402_PAY_TO", PAY_TO)
    monkeypatch.setenv("GUILD_BILLING_ENFORCED", "1")
    monkeypatch.delenv("GUILD_X402_NETWORK", raising=False)
    yield


def _required(response):
    return json.loads(base64.b64decode(
        response.headers[x402.PAYMENT_REQUIRED_HEADER]))


def test_misdirected_watchlist_post_gives_a_fresh_get_without_redirect():
    from app.main import app

    with TestClient(app) as client:
        before = len(store.events)
        error = client.post("/flags", follow_redirects=False)
        assert error.status_code == 405
        assert error.json()["detail"] == "Method Not Allowed"
        assert {s.strip() for s in error.headers["allow"].split(",")} == {"GET", "HEAD"}
        assert error.headers["cache-control"] == "no-store"
        assert "location" not in error.headers
        assert x402.PAYMENT_REQUIRED_HEADER not in error.headers
        assert len(store.events) == before
        hint = error.json()["recovery"]
        assert not hint["authorizes_replay"] and not hint["authorizes_payment"]
        assert hint["preview"] == "/flags/preview"
        basic = client.get(hint["preview"]).json()["basic"]
        assert hint["default_read"] == {"method": "GET", "path": basic["path"]}
        assert basic["path"] == "/flags?min_suspicion=0.4"
        new_request = client.get(basic["path"])
        assert new_request.status_code == 402
        terms = _required(new_request)
        assert terms["resource"]["url"] == payments.flags_request().resource_url
        assert terms["extensions"]["bazaar"]["info"]["input"]["method"] == "GET"
        assert terms["accepts"][0]["amount"] == "5000"


def test_wrong_watchlist_method_cannot_execute_or_forward_input(monkeypatch):
    from app.main import app

    def forbidden(*args, **kwargs):
        raise AssertionError("Wrong HTTP method reached the payment gateway")

    monkeypatch.setattr(payments, "authorize", forbidden)
    with TestClient(app) as client:
        before = len(store.events)
        error = client.post(
            "/flags?min_suspicion=0.8&secret=private-marker",
            json={"min_suspicion": "0.9", "note": "private-marker"},
            headers={"PAYMENT-SIGNATURE": "private-marker", "X-Payment": "private-marker",
                     "X-API-Key": "private-marker", "Authorization": "Payment private-marker",
                     "X-Forwarded-Host": "private-marker.invalid"},
            follow_redirects=False,
        )
        assert error.status_code == 405
        assert "private-marker" not in error.text + str(error.headers)
        assert "location" not in error.headers
        assert x402.PAYMENT_REQUIRED_HEADER not in error.headers
        assert "payment-response" not in error.headers
        assert set(error.json()) == {"detail", "recovery"}
        guide = error.json()["recovery"]
        assert guide["default_read"]["path"] == "/flags?min_suspicion=0.4"
        assert not guide["authorizes_replay"] and not guide["authorizes_payment"]
        assert len(store.events) == before


def test_wrong_method_guidance_does_not_add_a_post_route():
    from app.main import app

    with TestClient(app) as client:
        for method, url in [("DELETE", "/flags"), ("POST", "/flags/preview"),
                            ("POST", "/search")]:
            error = client.request(method, url, follow_redirects=False)
            assert error.status_code == 405
            assert "recovery" not in error.json()
        assert "post" not in app.openapi()["paths"]["/flags"]


def test_head_check_quotes_exact_get_without_recording_demand():
    from app.main import app

    cap = "registry-head-" + uuid.uuid4().hex[:8]
    with TestClient(app) as client:
        # Startup may seed labelled baseline evidence; snapshot after it.
        events_before = len(store.events)
        response = client.head(f"/check?capability={cap}")

        assert response.status_code == 402
        assert response.content == b""
        required = _required(response)
        assert required["x402Version"] == 2
        assert required["resource"]["url"].endswith(
            f"/check?capability={cap}&signed=false&ttl_seconds=3600"
        )
        assert required["extensions"]["bazaar"]["info"]["input"] == {
            "type": "http",
            "method": "GET",
            "queryParams": {
                "capability": cap,
                "signed": "false",
                "ttl_seconds": "3600",
            },
        }
        assert len(store.events) == events_before
        assert cap not in client.get("/capabilities").json()["unmet_demand"]


def test_payment_bearing_head_never_enters_settlement(monkeypatch):
    from app.main import app

    def forbidden(*args, **kwargs):
        raise AssertionError("HEAD must not enter authorization or settlement")

    monkeypatch.setattr(payments, "authorize", forbidden)
    with TestClient(app) as client:
        response = client.head(
            "/check?capability=fact-check",
            headers={
                x402.PAYMENT_SIGNATURE_HEADER: base64.b64encode(
                    b'{"x402Version":2}'
                ).decode(),
                "X-API-Key": "ak_must_not_be_charged",
            },
        )

    assert response.status_code == 402
    required = _required(response)
    assert required["resource"]["url"].endswith(
        "/check?capability=fact-check&signed=false&ttl_seconds=3600"
    )


def test_head_signed_quote_preserves_signed_get_semantics():
    from app.main import app

    with TestClient(app) as client:
        response = client.head(
            "/check?capability=research&signed=true&ttl_seconds=7200"
        )

    assert response.status_code == 402
    required = _required(response)
    assert required["resource"]["url"].endswith(
        "/check?capability=research&signed=true&ttl_seconds=7200"
    )
    assert required["extensions"]["bazaar"]["info"]["input"]["method"] == "GET"
