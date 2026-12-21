"""Two isolated worker processes. Disposable SQLite files. No network or payments."""
import json
import os
from pathlib import Path
import secrets
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "sdk"))
from agentguild_intent import IntentJournal, Hold, TermsConflict
from agentguild_order import Router

BUYER, JOB = b"fictional buyer", b"creator intent J"
TERMS = b"test/order/1|seller=S|report=daily|quantity=1|cost=5"
CHANGED = TERMS[:-1] + b"6"
LOST = 73


def require(flag):
    if not flag:
        raise ValueError("journal comparison failed")


def count(path):
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as db:
        n, claims, auths = db.execute(
            "SELECT count(*), count(claim), count(authorization) FROM reservations").fetchone()
        require(claims == auths == db.execute("SELECT count(*) FROM jobs").fetchone()[0] == 0)
        return n


def conflict(fn, *args):
    try:
        fn(*args)
    except TermsConflict as exc:
        require(exc.code == "terms_conflict")
        return exc.code
    raise ValueError("expected a conflict")


def worker():
    folder, local, remote, mode = json.load(sys.stdin)
    base = Path(folder)
    buyer = IntentJournal(base / "buyer.sqlite", local)
    router = Router(base / "seller.sqlite", remote)
    if mode in ("w1", "race"):
        try:
            key = buyer.claim_reservation(BUYER, JOB, router.issuer, TERMS)
        except Hold:
            if mode != "race":
                raise
            return "held"
        router.reserve(BUYER, key, TERMS)
        if mode == "w1":
            # SQLite has committed. The response is lost before the buyer stores it.
            os._exit(LOST)
        return "reserved"
    require(mode == "w2")
    return buyer.recover(router, BUYER, JOB, TERMS, authenticated_free_lookup=True)


def run_child(base, local, remote, modes):
    children = []
    try:
        for mode in modes:
            process = subprocess.Popen([sys.executable, "-IB", str(Path(__file__).resolve()), "worker"],
                                       stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
            children.append((mode, process))
        for mode, proc in children:
            proc.stdin.write(json.dumps([str(base), local, remote, mode]) + "\n")
            proc.stdin.close()
        result = []
        for mode, proc in children:
            code = proc.wait(timeout=45)
            output = proc.stdout.read()
            proc.stdout.close()
            require(code == (LOST if mode == "w1" else 0))
            result.append(None if code == LOST else json.loads(output))
        return result
    finally:
        for _, proc in children:
            if proc.poll() is None:
                proc.kill()
                proc.wait()


def setup(folder):
    local = IntentJournal.create(folder / "buyer.sqlite")
    remote = Router.create(folder / "seller.sqlite")
    early = IntentJournal(folder / "buyer.sqlite", local).enroll(
        BUYER, JOB, Router(folder / "seller.sqlite", remote).issuer, TERMS)
    return local, remote, early


def compare():
    with TemporaryDirectory() as tmp:
        folder = Path(tmp).resolve()
        local, remote, early = setup(folder)
        src, dest = folder / "buyer.sqlite", folder / "seller.sqlite"
        run_child(folder, local, remote, ["w1"])
        with sqlite3.connect(src.as_uri() + "?mode=ro", uri=True) as db:
            key, sent, bound, prior = db.execute(
                "SELECT intent_key,sent,bound,prior FROM intents").fetchone()
        require(sent == 1 and bound is None and prior is None and count(dest) == 1)
        seller = Router(dest, remote)
        original = seller.find(BUYER, key, TERMS)
        recovered, = run_child(folder, local, remote, ["w2"])
        require(recovered["key_commitment"] == early and recovered["phase"] == "reserved"
                and recovered["revision"] == 0 and recovered["payment_hold"]
                and recovered["settlement"] == recovered["entitlement"] == "unknown"
                and not recovered["authorized_actions"] and count(dest) == 1
                and all(original[k] == recovered[k] for k in ("order_reference", "binding")))
        local_check = conflict(IntentJournal(src, local).enroll, BUYER, JOB, seller.issuer, CHANGED)
        reserve_check = conflict(seller.reserve, BUYER, key, CHANGED)
        lookup_check = conflict(seller.find, BUYER, key, CHANGED)
        require(count(dest) == 1 and seller.find(BUYER, key, TERMS) == original)
        second = b"new deliberate intent J2"
        creator = IntentJournal(src, local)
        fresh = creator.enroll(BUYER, second, seller.issuer, TERMS)
        key2 = creator.claim_reservation(BUYER, second, seller.issuer, TERMS)
        separate = seller.reserve(BUYER, key2, TERMS)
        require(count(dest) == 2 and fresh != early and key2 != key
                and separate["order_reference"] != original["order_reference"])
    with TemporaryDirectory() as tmp:
        dest = Path(tmp).resolve() / "negative.sqlite"
        seller = Router(dest, Router.create(dest))
        # No stable key. A router cannot infer that these are the same intent.
        refs = {seller.reserve(BUYER, secrets.token_bytes(32), TERMS)["order_reference"]
                for _ in range(2)}
        require(len(refs) == count(dest) == 2)
    with TemporaryDirectory() as tmp:
        base = Path(tmp).resolve()
        local, remote, _ = setup(base)
        race = run_child(base, local, remote, ["race"] * 8)
        require(race.count("reserved") == count(base / "seller.sqlite") == 1 and race.count("held") == 7)
    # Only comparison labels leave the disposable example. No principal,
    # key, terms, order locator or linkable commitment is printed.
    return {
        "protocol": "agent-guild/intent-comparison/1", "fictional": True,
        "before_dispatch": {"job": "J", "intent": "K1", "terms": "T1", "persisted": True},
        "w1": {"reservation_rows": 1, "worker_exited": True, "reference_known_to_buyer": False},
        "w2": {"operation": "find_then_status", "reservation_rows": 1, "same_commitment": True,
               "same_reference": True, "same_binding": True, "phase": recovered["phase"],
               "revision": recovered["revision"], "payment_hold": True},
        "same_key_changed_terms": {"enroll": local_check, "reserve": reserve_check, "find": lookup_check,
                                   "reservation_rows": 1, "original_unchanged": True},
        "new_intent_same_terms": {"distinct_references": 2},
        "two_independent_worker_keys": {"reservation_rows": len(refs)},
        "shared_intent_processes": {"workers": len(race), "reserved": race.count("reserved"),
                                     "held": race.count("held")},
        "settlement": "unknown", "entitlement": "unknown", "payments": 0, "signatures": 0,
        "authorized_actions": [],
    }


if __name__ == "__main__":
    if sys.argv[1:] == ["worker"]:
        print(json.dumps(worker()))
    elif not sys.argv[1:]:
        print(json.dumps(compare(), indent=2))
    else:
        raise SystemExit("run without arguments")
