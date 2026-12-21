"""Synthetic status race with two AG 2.21 journals. No HTTP or wallet.

Run in a trusted copy. Temporary files are private to this exercise. Eight
threads reopen both journals with a shared clock and a pinned local identity.
"""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import importlib.util
import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent


def need(ok):
    if not ok:
        raise ValueError("fixture mismatch")


def module(name, path, pin=None):
    if pin:
        need(sha256(path.read_bytes()).hexdigest() == pin)
    spec = importlib.util.spec_from_file_location(name, path)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


def demo():
    sdk = HERE.parent.parent/"sdk"
    journal = module("buyer", sdk/"agentguild_purchase.py",
                     "664a0dc6235a49e8ad4518c4faa321cf5857fdf922228ee1f1774b0febdc9c66")
    status = module("watch", sdk/"agentguild_status.py",
                    "2975e512f04f592311bbcef52d7d119d03ac8c32c07c22d718bcaa8f7f500b10")
    state = module("state", HERE/"state.py")
    now = 1_800_000_000
    status.time = SimpleNamespace(time_ns=lambda: now*1_000_000_000)
    workers = 8
    order = b"fictional purchase"
    request, terms = b"fictional request", b"fictional terms"
    lookup = b"fictional buyer | seller | GET | order status"
    issued, stored, slots = [], [], []

    async def issue():
        issued.append(1)
        return b"inert marker only"

    async def keep(data):
        stored.append(data)

    with tempfile.TemporaryDirectory() as tmp:
        pay_path, status_path = Path(tmp)/"purchase", Path(tmp)/"status"
        pay_id = journal.PurchaseJournal.create(pay_path)
        status_id = status.StatusJournal.create(status_path)

        def buyer():
            return journal.PurchaseJournal(pay_path, pay_id)

        def watcher():
            return status.StatusJournal(status_path, status_id)

        def prepare():
            return asyncio.run(buyer().prepare(order,request,terms,issue=issue,persist=keep))

        def claim(free):
            return watcher().claim(order,lookup,verified_free_read=free,
                                   payment_disabled=True,redirects_disabled=True)

        # The initiating worker sees no reply. A separate trusted local record
        # is assumed to bind this fictional order to a free, read-only status.
        need(prepare() == stored[0])
        watcher().watch(order,lookup,max_reads=3,min_interval=2,deadline=now+90)
        try:
            claim(False)
        except status.Hold:
            need(watcher().inspect(order,lookup)["reads"] == 0)
        else:
            raise ValueError("unknown price consumed a slot")

        def race(expected):
            gate = threading.Barrier(workers)

            def resume(_):
                gate.wait(timeout=20)
                try:
                    prepare()
                except journal.Hold as error:
                    need(str(error) == "already claimed")
                else:
                    raise ValueError("repeat issue")
                try:
                    return claim(True)
                except status.Hold as error:
                    need(str(error) == "no slot for a status read")
                    return None

            with ThreadPoolExecutor(max_workers=workers) as pool:
                tickets = [x for x in pool.map(resume,range(workers)) if x is not None]
            slots.append(len(tickets))
            need(len(tickets) == expected)
            return tickets[0] if tickets else None

        ticket = race(1)
        pending = json.loads((HERE/"example.json").read_bytes())
        first = state.inspect_reply(pending["profile"],pending["http"],pending["body"])
        need(first["observation"] == "delivery_pending" and first["decision"] == "hold")
        watcher().record(order,lookup,ticket,outcome="pending",retry_after_seconds=9)
        now += 8
        race(0)
        now += 1
        ticket = race(1)
        # A second interruption happens after reserving the read. No lease
        # reset on process loss. Extra workers cannot take over the slot.
        now += 20
        race(0)
        stuck = watcher().inspect(order,lookup)
        need(stuck["state"] == "in_flight" and stuck["reads"] == 2)

        # The holder returns. A claimed result is still unverified.
        body = dict(pending["body"],terminal=True,deliveryStatus="delivered",
                    delivery={"status":"delivered","errorCode":None})
        second = state.inspect_reply("shop_status",200,body)
        need(second["observation"] == "result_reported" and second["delivery_verified"] is False)
        watcher().record(order,lookup,ticket,outcome="inconclusive")
        now += 3
        race(0)
        final = watcher().inspect(order,lookup)
        need(final["state"] == "inconclusive" and final["reads"] == 2 and len(issued) == len(stored) == 1)
        need(not final["authorizes_payment"] and not final["authorizes_replay"])
        return dict(synthetic=True, workers=workers, blocked_repeat_preparations=5*workers,
                    prepared_markers=len(issued), reservations=slots, reads_sent=0,
                    observed=[first["observation"],second["observation"]], journal=final["state"],
                    decision="hold", authorized_actions=[])


if __name__ == "__main__":
    print(json.dumps(demo(),sort_keys=True))
