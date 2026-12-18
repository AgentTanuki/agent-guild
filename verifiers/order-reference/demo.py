"""Synthetic router and buyer. No socket, remote calls, credentials, signatures or payments."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import importlib.util
import json
from io import BytesIO
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Barrier

SDK = Path(__file__).resolve().parents[2] / "sdk"


def module(name):
    spec = importlib.util.spec_from_file_location(name, SDK / (name + ".py"))
    obj = importlib.util.module_from_spec(spec)
    sys.modules[name] = obj
    spec.loader.exec_module(obj)
    return obj


handoff = module("agentguild_handoff")
orders = module("agentguild_order")
Hold = orders.Hold
Router = orders.Router

# Opaque *synthetic* byte values used only inside a new temporary journal.
BUYER = b"test-tenant/test-client"
KEY = b"job-001"
TERMS = b"example v1 | GET /report?period=daily | payer A | payee B | asset C | network 8453 | 5000 units"
ARGS = (BUYER, KEY, TERMS)
AUTH = (8453, b"T"*20, b"P"*20, b"N"*32)
EVENT = (8453, b"X"*32, 2)
FILE = b"sample result"


def race(action, workers=8):
    """Require every worker to reach the barrier before trying one operation."""
    barrier = Barrier(workers, timeout=10)

    def once(_):
        barrier.wait()
        try:
            return action()
        except Hold:
            return None

    with ThreadPoolExecutor(max_workers=workers) as executor:
        return [x for x in executor.map(once, range(workers)) if x is not None]


def ask(instance, card, prior=None):
    """Simulate trusted middleware and a status-only request. No sockets."""
    nonce = orders.challenge()
    body = orders.query(card["order_reference"], nonce)
    env = {"REQUEST_METHOD": "POST", "PATH_INFO": "/order-status", "CONTENT_TYPE": "application/json",
           "ag.verified_principal": BUYER, "wsgi.input": BytesIO(body), "CONTENT_LENGTH": str(len(body))}
    head = []
    output = b"".join(orders.status_app(instance)(env, lambda code, headers: head.append((code, dict(headers)))))
    if head[0][0] != "200 OK" or head[0][1]["Cache-Control"] != "no-store":
        raise Hold("no usable status")
    return orders.read_status(output, card, read_challenge=nonce, prior=prior)


def run():
    with TemporaryDirectory() as folder:
        path = Path(folder) / "test.db"
        identity = Router.create(path)

        def router():
            return Router(path, identity)

        # Drop the first reservation reply. Replay the same free preparation.
        before = router().reserve(*ARGS)
        cards = race(lambda: router().find(*ARGS))
        if len(cards) != 8 or any(c != before for c in cards):
            raise Hold("reservation recovery")
        card = orders.pin(cards[0], issuer=router().issuer, principal=BUYER, key=KEY, terms=TERMS)
        history = []

        def observe():
            history.append(ask(router(), card, history[-1] if history else None))

        observe()
        tickets = race(lambda: router().claim(*ARGS, card))
        if len(tickets) != 1:
            raise Hold("claim count")
        observe()
        router().record_authorization(*ARGS, card, tickets[0], AUTH)
        # Signed intent observed, HTTP response lost. No order ID in that response is needed.
        observe()
        unresolved = orders.review(inclusion="absent_in_checked_range")
        # This next part models a DIFFERENT observation, a later verified settlement.
        router().admit_verified(*ARGS, card, AUTH, verified_event=EVENT)
        observe()
        work = race(lambda: router().start(*ARGS, card))
        if len(work) != 1:
            raise Hold("work count")
        observe()
        router().finish(*ARGS, card, work[0], FILE)
        # Drop the delivery and read back from a new router object on the same journal.
        observe()
        retrieved = race(lambda: router().original(*ARGS, card))
        if len(retrieved) != 8 or any(r != FILE for r in retrieved):
            raise Hold("receipt recovery")
        received = orders.review(expected_file_sha256=sha256(FILE).hexdigest(),
                                 candidate=retrieved[0], inclusion="confirmed")
        return dict(workers=8, reservation_replies=len(cards), distinct_references=1,
                    single_claims=len(tickets), work_claims=len(work), reads=len(retrieved),
                    phases=[r["phase"] for r in history],
                    reference_echoes=sum(r["order_reference"] == card["order_reference"] for r in history),
                    timeout=unresolved, later_synthetic_delivery=received,
                    signatures_created=0, payments_sent=0, external_calls=0)


if __name__ == "__main__":
    print(json.dumps(run(), sort_keys=True, indent=2))
