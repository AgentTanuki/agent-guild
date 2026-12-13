"""Offline buyer fault injection. No RPC, real signatures, or money."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import httpx
import pytest
from x402 import x402Client
from x402.http.clients.httpx import PaymentError, x402AsyncTransport
from x402.http.x402_http_client import x402HTTPClient

from app import main, payments, watchlist, x402, x402_confirm
from app.artifacts.agentguild_purchase import Hold, PurchaseJournal
from tests.test_payment_identifier import _pid, _with_pid
from tests.test_payment_recovery_no_identifier import _anchor, fac, mainnet_store
from tests.test_watchlist_evidence import ring
from tests.test_x402_v2 import make_payload


@pytest.fixture
def journal(tmp_path):
    path = tmp_path / "journal.db"
    return path, PurchaseJournal.create(path)


ARGS = (b"order:private-id", b"GET https://seller.example/report", b"private price and payee")
ORIGINAL = b"private payment header"


async def issue():
    return ORIGINAL


async def persist(original):
    assert original == ORIGINAL


def prepare(journal, args=ARGS, **overrides):
    callbacks = {"issue": issue, "persist": persist, **overrides}
    return asyncio.run(PurchaseJournal(*journal).prepare(*args, **callbacks))


def test_one_winner_no_plaintext_and_no_reopen(journal):
    ready = Barrier(8)
    signatures = []

    async def sign():
        signatures.append(1)
        return ORIGINAL

    def worker(_):
        ready.wait(timeout=15)
        try:
            return prepare(journal, issue=sign)
        except Hold:
            return None

    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(worker, range(8)))
    assert results.count(ORIGINAL) == 1 and results.count(None) == 7
    assert len(signatures) == 1
    path, identity = journal
    assert all(raw not in path.read_bytes() for raw in (*ARGS, ORIGINAL))
    with pytest.raises(FileExistsError):
        PurchaseJournal.create(path)
    router = PurchaseJournal(*journal)
    for bad in [False, None, 1, "true"]:
        with pytest.raises(Hold):
            router.original_only(*ARGS, ORIGINAL, seller_replay_verified=bad)
    for field in range(4):
        values = [*ARGS, ORIGINAL]
        values[field] += b"changed"
        with pytest.raises(Hold):
            router.original_only(*values, seller_replay_verified=True)
    with pytest.raises(Hold):
        prepare((path, "wrong"), issue=sign)
    with pytest.raises(Hold):
        prepare((path.with_name("missing"), identity), issue=sign)
    assert not path.with_name("missing").exists()
    router.finish(*ARGS, ORIGINAL)
    with pytest.raises(Hold):
        router.original_only(*ARGS, ORIGINAL, seller_replay_verified=True)
    with pytest.raises(Hold):
        prepare(journal, issue=sign)
    assert len(signatures) == 1


@pytest.mark.parametrize("when", ["issue", "persist"])
def test_ambiguous_crash_never_reclaims(journal, when):
    async def fail(*args):
        raise TimeoutError

    with pytest.raises(TimeoutError):
        prepare(journal, **{when: fail})
    with pytest.raises(Hold):
        prepare(journal)
    with pytest.raises(Hold):
        PurchaseJournal(*journal).original_only(*ARGS, ORIGINAL, seller_replay_verified=True)


@pytest.mark.parametrize("bad", [None, b"", "not bytes", bytearray(b"a")])
def test_invalid_inputs_before_issue(journal, bad):
    async def forbidden():
        pytest.fail("issued an invalid request")

    for field in range(3):
        values = list(ARGS)
        values[field] = bad
        with pytest.raises(Hold):
            prepare(journal, values, issue=forbidden)


def test_original_cannot_be_reassigned_to_a_second_purchase(journal):
    prepare(journal)
    with pytest.raises(Hold):
        prepare(journal, (b"second order", *ARGS[1:]))


@pytest.mark.parametrize("guarded", [False, True], ids=["stock-retry", "journal"])
def test_lost_http_reply_with_real_sdk_and_restarted_seller(
        mainnet_store, fac, journal, monkeypatch, guarded):
    db = mainnet_store()
    monkeypatch.setattr(main, "store", db)
    _anchor(monkeypatch)
    monkeypatch.setattr(x402_confirm, "confirm_settlement",
                        lambda *a, **kw: {"confirmed": True})
    ring(db)
    version = watchlist.preview(db)["version"]
    request = payments.signed_watchlist_request(version)
    url = request.resource_url
    authorizations, vault, replies = [], [], []
    http = x402HTTPClient(x402Client())

    async def mint(required):
        assert required.resource.url == url
        assert required.accepts[0] == x402.requirements(request.cost)
        payload = _with_pid(make_payload(request, cost=request.cost), _pid())
        authorizations.append(payload)
        return payload

    monkeypatch.setattr(http, "create_payment_payload", mint)
    asgi = httpx.ASGITransport(app=main.app)

    async def transport(req):
        response = await asgi.handle_async_request(req)
        await response.aread()
        if req.headers.get("PAYMENT-SIGNATURE"):
            assert response.status_code == 200, response.text
            replies.append((req.headers["PAYMENT-SIGNATURE"], response.content))
            if len(replies) == 1:
                raise httpx.ReadTimeout("lost after the seller prepared the result")
        return response

    async def run():
        wire = httpx.MockTransport(transport)
        async with httpx.AsyncClient(transport=wire if guarded else
                                     x402AsyncTransport(http, wire)) as client:
            if guarded:
                quote = await client.get(url)
                assert quote.status_code == 402
                required = http.get_payment_required_response(quote.headers.get, quote.json())
                keys = (b"order 42", b"GET " + url.encode(), quote.headers["PAYMENT-REQUIRED"].encode())

                async def create():
                    payload = await http.create_payment_payload(required)
                    return http.encode_payment_signature_header(payload)["PAYMENT-SIGNATURE"].encode()

                async def save(data):
                    vault.append(data)

                first = await PurchaseJournal(*journal).prepare(*keys, issue=create, persist=save)
                with pytest.raises(httpx.ReadTimeout):
                    await client.get(url, headers={"PAYMENT-SIGNATURE": first})
            else:
                with pytest.raises(PaymentError, match="lost after"):
                    await client.get(url)
            monkeypatch.setattr(main, "store", mainnet_store())
            if guarded:
                worker = PurchaseJournal(*journal)
                with pytest.raises(Hold):
                    await worker.prepare(*keys, issue=create, persist=save)
                header = worker.original_only(*keys, vault[0], seller_replay_verified=True)
                recovered = await client.get(url, headers={"PAYMENT-SIGNATURE": header})
                assert recovered.headers["X-Guild-Payment-Idempotent-Replay"] == "true"
                assert replies[0] == replies[1]
                assert recovered.json()["document"]["version"] == version
                worker.finish(*keys, header)
            else:
                await client.get(url)
                assert replies[0][0] != replies[1][0]

    asyncio.run(run())
    assert len(replies) == 2
    assert len(authorizations) == len(fac.settle_calls) == (1 if guarded else 2)
