"""Eight buyers with separate journals compete for a seller's single free view.

Only local processes, standard SQLite, test clocks and synthetic jobs. The
seller's side runs as a local handler in each process for the concurrency test.
No network, customer material, external services or cryptocurrency.
"""
from hashlib import sha256
import json
import multiprocessing as mp
import os
from pathlib import Path
import tempfile
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from first_status import FirstStatus, scope
from agentguild_status import StatusJournal
from agentguild_status_terms import verify, signing_bytes

T = 1_800_000_000
WORKERS = 8
ORDERS = 12
ACCOUNT = b"fictional-session-principal"
REQUEST = b"synthetic-render"
REQUIREMENTS = dict(verified_free_read=True, payment_disabled=True, redirects_disabled=True)


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def context(i):
    return dict(seller=b"test.invalid", principal=ACCOUNT, operation=("recovery-key-%d" % i).encode(),
                request_sha256=sha256(REQUEST).hexdigest(), target=b"/v1/retained-first-status",
                quote_digest=sha256(b"example terms v1").digest())


def prepare(service, i, signing_key):
    ctx = context(i)
    args = (ACCOUNT, ctx["operation"], REQUEST)
    initial = service.admit(*args, verified_event=(8453, (i+1).to_bytes(32, "big"), 0))
    check(initial["state"] == "queued", "original admission")
    terms = service.issue(context=ctx, starts_at=T, expires_at=T+60)
    if i % 2:
        owner = service.start(*args)
        service.finish(*args, owner, b"synthetic result")
    # No task ID or job receipt is transmitted here. The offer and its binding
    # need to be available independently of any lost status response.
    message = signing_bytes(terms["status_read"], terms["binding_sha256"])
    return json.dumps({**terms, "signature": signing_key.sign(message).hex()}).encode()


def inspect(raw, pub, ctx, second=54):
    return verify(raw, expected_binding=scope(**ctx), public_key=pub, now=T+second,
                  clock_error=1, read_budget=4, trusted_until=T+80,
                  access="session", key="client_key", session_until=T+65)


def read(service, ctx, **overrides):
    return service.read(**{**dict(context=ctx, authenticated_principal=ACCOUNT, session_until=T+65,
                                   exact_cap="0", cached_only=False), **overrides})


def worker(worker_id, base, seller_pin, offers, public_key, gate, out):
    # Every client has its own authoritative local journal, and only the seller
    # database is shared. Isolated buyers do not see each other's claims.
    path = base / ("client-%d.db" % worker_id)
    client = StatusJournal(path, StatusJournal.create(path))
    seller = FirstStatus(base / "seller.db", seller_pin)
    result = []
    with patch("agentguild_status._now", return_value=(T+54)*10**9):
        for i, raw in enumerate(offers):
            ctx = context(i)
            pair = (ctx["operation"], bytes.fromhex(scope(**ctx)))
            check(inspect(raw, public_key, ctx)["signed_zero_price"], "missing verified price")
            client.watch(*pair, max_reads=1, min_interval=1, deadline=T+60)
            ticket = client.claim(*pair, **REQUIREMENTS)
            gate.wait(timeout=30)
            check(inspect(raw, public_key, ctx)["signed_zero_price"], "recheck terms")
            with patch("first_status._now", return_value=T+59):
                data, fresh = read(seller, ctx)
            doc = json.loads(data)
            check(doc["binding_sha256"] == scope(**ctx) and doc["fee_atomic"] == "0"
                  and not doc["delivery_proven"] and not doc["authorizes_payment"]
                  and not doc["authorizes_replay"], "snapshot")
            expected = "stored" if i % 2 else "queued"
            check(doc["snapshot"]["state"] == expected, "wrong state")
            # Persisting a seller status is never independently verified delivery.
            client.record(*pair, ticket, outcome="inconclusive")
            result.append((sha256(data).digest(), int(fresh), expected))
    out.put(result)


def stop_after_commit(base, pin, index):
    seller = FirstStatus(base / "seller.db", pin)
    with patch("first_status._now", return_value=T+47):
        _, fresh = read(seller, context(index))
    os._exit(41 if fresh else 42)


def experiment():
    spawn = mp.get_context("spawn")
    key = Ed25519PrivateKey.generate()
    pub = key.public_key().public_bytes_raw()
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        path = base / "seller.db"
        pin = FirstStatus.create(path)
        seller = FirstStatus(path, pin)
        offers = [prepare(seller, i, key) for i in range(ORDERS)]
        for i, raw in enumerate(offers):
            check(inspect(raw, pub, context(i), 54)["signed_zero_price"] and
                  inspect(raw, pub, context(i), 55)["reason"] == "insufficient_time", "boundary")
        dropped = prepare(seller, ORDERS, key)
        gate = spawn.Barrier(WORKERS)
        queue = spawn.Queue()
        team = [spawn.Process(target=worker, args=(i, base, pin, offers, pub, gate, queue))
                for i in range(WORKERS)]
        try:
            for item in team:
                item.start()
            for item in team:
                item.join(timeout=60)
                check(item.exitcode == 0, "worker failed")
            results = [queue.get(timeout=10) for _ in team]
        finally:
            for item in team:
                if item.is_alive():
                    item.terminate()
                    item.join(10)
            queue.close()
            queue.join_thread()
        check(all(len(batch) == ORDERS for batch in results), "order count")
        per_order = list(zip(*results, strict=True))
        for attempts in per_order:
            check(sum(e[1] for e in attempts) == 1 and len({e[0] for e in attempts}) == 1, "race")
        check(len({a[0][0] for a in per_order}) == ORDERS, "different jobs")
        failed = spawn.Process(target=stop_after_commit, args=(base, pin, ORDERS))
        failed.start()
        failed.join(timeout=30)
        if failed.is_alive():
            failed.terminate()
            failed.join(10)
        check(failed.exitcode == 41, "failure simulation")
        # The pending job advances after the crash. A fresh observation would
        # see the result. A retained observation must still say queued.
        args = (ACCOUNT, context(ORDERS)["operation"], REQUEST)
        ticket = seller.start(*args)
        seller.finish(*args, ticket, b"after the crash")
        check(seller.lookup(*args)["state"] == "stored", "job progression")
        check(inspect(dropped, pub, context(ORDERS), 54)["signed_zero_price"], "outside authority")
        with patch("first_status._now", return_value=T+59):
            cached, created = read(FirstStatus(path, pin), context(ORDERS), cached_only=True)
        old = json.loads(cached)
        check(not created and old["snapshot"]["state"] == "queued" and old["observed_at"] == T+47,
              "stale response must remain labelled")
        return dict(clients=WORKERS, jobs=ORDERS, local_claims=WORKERS*ORDERS, fresh_views=ORDERS,
                    copies=(WORKERS-1)*ORDERS, distinct_views=ORDERS, fee_atomic=0, network_calls=0,
                    insufficient_time_holds=ORDERS, crash_recovery=dict(observed="queued", actual="stored",
                    fresh_views_after_crash=0, delivery_proven=False), real_transfers=0)


if __name__ == "__main__":
    print(json.dumps(experiment(), indent=2))
