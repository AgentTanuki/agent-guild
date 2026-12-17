"""Replay eight buyer journeys on the two AG HTTP handlers using only test doubles.

Optional test from repository root. Requires the Guild test environment.
PYTHONPATH=live/guild python -m pytest -q -s verifiers/watchlist/route_cases.py
"""

import json
import os
import socket

from fastapi.testclient import TestClient
import pytest

from app import main, payments, state, x402_confirm
from tests.test_payment_identifier import _pid, _with_pid
from tests.test_payment_recovery_no_identifier import _anchor, mainnet_store, fac
from tests.test_watchlist_evidence import ring
from tests.test_x402_cdp_settlement import _receipt
from tests.test_x402_v2 import make_payload, sig_header


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def blocked(*args, **kwargs):
        raise AssertionError("network unavailable")

    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket.socket, "connect_ex", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)
    monkeypatch.setenv("GUILD_ABUSE_CONTROLS", "0")
    monkeypatch.setenv("GUILD_DISCOVERY_REACH_CACHE", "0")


@pytest.mark.parametrize("product", ["basic", "signed"])
@pytest.mark.parametrize("mode", ["implicit", "payment_identifier"])
def test_buyer(mainnet_store, fac, monkeypatch, product, mode):
    explicit = mode == "payment_identifier"
    signed = product == "signed"
    _anchor(monkeypatch, block=15)
    amount = 50000 if signed else 5000
    monkeypatch.setattr(x402_confirm, "_get_receipt", lambda tx, timeout=15.0: _receipt(amount=amount))

    def boot():
        db = mainnet_store()
        monkeypatch.setattr(main, "store", db)
        assert db is state.store
        return db, TestClient(main.app)

    store, client = boot()
    a, b = ring(store)
    preview = client.get("/flags/preview").json()
    url = preview["evidence_url"] if signed else preview["basic"]["path"]
    bad = "/flags/evidence?version=bad" if signed else "/flags?min_suspicion=2"
    req = payments.signed_watchlist_request(preview["version"]) if signed else payments.flags_request()
    assert req.cost * 1000 == amount

    def fake_headers(identity):
        payload = make_payload(req, cost=req.cost)
        if explicit:
            payload = _with_pid(payload, identity)
        return {"PAYMENT-SIGNATURE": sig_header(payload)}

    events = []

    def visit(label, path, headers, expected, settles=0, replay=False):
        before = len(fac.settled_nonces)
        attempts = len(fac.settle_calls)
        r = client.get(path, headers=headers, follow_redirects=False)
        assert r.status_code == expected
        assert len(fac.settled_nonces) - before == settles
        assert len(fac.settle_calls) - attempts == settles
        assert (r.headers.get("X-Guild-Payment-Idempotent-Replay") == "true") == replay
        events.append(dict(label=label, status=r.status_code, settles=settles, replay=replay))
        return r

    ident = _pid()
    original = fake_headers(ident)
    visit("bad_input", bad, fake_headers(_pid()), 422)
    assert not fac.verify_calls
    first = visit("initial", url, original, 200, settles=1)
    client.close()
    store, client = boot()
    two = visit("original_on_restart", url, original, 200, replay=True)
    assert two.content == first.content
    if explicit:
        visit("changed_payment_same_id", url, fake_headers(ident), 409)
    visit("fresh_purchase", url, fake_headers(_pid()), 200, settles=1)
    store.add_custodial_attestation(a, b, "example", 1.0, "task2", "")
    assert client.get("/flags/preview").json()["version"] != preview["version"]
    client.close()
    store, client = boot()
    after = visit("original_after_update", url, original, 200, replay=True)
    assert after.content == first.content
    visit("fresh_after_update", url, fake_headers(_pid()), 409 if signed else 200,
          settles=0 if signed else 1)
    client.close()
    record = dict(product=product, mode=mode, store=os.environ["GUILD_STORE"], atomic=amount, steps=events)
    print("TEST_ONLY " + json.dumps(record, sort_keys=True))
