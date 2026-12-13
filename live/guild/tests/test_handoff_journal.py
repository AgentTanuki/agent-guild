"""Receiver crash and contention tests. No seller, chain, credential or payment."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
import sqlite3
import subprocess
import sys
from threading import Barrier

import pytest

from app.artifacts.agentguild_handoff import HandoffJournal, Hold, MAX_RESULT


CALL = (b"account-a", b"order-one", b"report:daily")
OTHER = (b"account-b", *CALL[1:])
CHANGED = (*CALL[:2], b"report:weekly")
OUTPUT = b"sealed object\x00\xff"
EVENT = (8453, b"\x01" * 32, 0)


@pytest.fixture
def location(tmp_path):
    path = tmp_path / "handoff.db"
    return path, HandoffJournal.create(path)


def test_lost_reply_and_read_after_restart(location):
    receiver = HandoffJournal(*location)
    assert receiver.lookup(*CALL) == {"state": "unknown"}
    job = receiver.admit(*CALL, verified_event=EVENT)
    assert job["state"] == "queued"
    assert receiver.lookup(*CALL) == job
    ticket = receiver.start(*CALL)
    assert receiver.lookup(*CALL)["state"] == "started_outcome_unknown"
    recorded = receiver.finish(*CALL, ticket, OUTPUT)
    # The reply with task_id was lost. A new process only knows the original input.
    restarted = HandoffJournal(*location)
    status = restarted.lookup(*CALL)
    assert status == recorded == restarted.admit(*CALL, verified_event=EVENT)
    assert status["task_id"] == job["task_id"]
    assert status["state"] == "stored"
    assert status["result_sha256"] == sha256(OUTPUT).hexdigest()
    assert restarted.original(*CALL) == OUTPUT
    assert restarted.finish(*CALL, ticket, OUTPUT) == status
    assert ticket not in location[0].read_bytes()
    for raw in (*CALL, EVENT[1]):
        assert raw not in location[0].read_bytes()
    for failed in (lambda: restarted.start(*CALL), lambda: restarted.original(*CHANGED),
                   lambda: restarted.finish(*CALL, ticket, OUTPUT + b"changed"),
                   lambda: restarted.finish(*CALL, b"wrong", OUTPUT)):
        with pytest.raises(Hold):
            failed()
    assert restarted.original(*CALL) == OUTPUT


def test_conflict_receipt_can_be_recomputed_and_never_changes_the_binding(location):
    store = HandoffJournal(*location)
    first = store.admit(*CALL)
    refusal = {"state": "request_conflict", "task_id": first["task_id"],
               "bound_sha256": sha256(CALL[2]).hexdigest(),
               "presented_sha256": sha256(CHANGED[2]).hexdigest()}
    for op in [store.admit, store.lookup, store.close_if_absent]:
        assert op(*CHANGED) == refusal
    with pytest.raises(Hold):
        store.start(*CHANGED)
    assert store.lookup(*CALL) == first
    assert store.close_if_absent(*CALL) == first
    assert store.lookup(*OTHER) == {"state": "unknown"}
    assert store.admit(*OTHER)["task_id"] != first["task_id"]


def test_one_event_one_allocation_including_across_tenants(location):
    store = HandoffJournal(*location)
    first = store.admit(*CALL, verified_event=EVENT)
    for candidate in [None, (EVENT[0], EVENT[1], 1)]:
        assert store.admit(*CALL, verified_event=candidate) == {"state":"event_conflict"}
    for call in (OTHER, (CALL[0], b"order-two", CALL[2])):
        assert store.admit(*call, verified_event=EVENT) == {"state":"event_conflict"}
        assert store.lookup(*call) == {"state":"unknown"}
    assert first == store.lookup(*CALL)
    # Distinct logs in one transaction, and the same coordinates on a different chain.
    assert store.admit(*OTHER, verified_event=(*EVENT[:2], 1))["state"] == "queued"
    assert store.admit(b"account-c", *CALL[1:], verified_event=(1, *EVENT[1:]))["state"] == "queued"
    ticket = store.start(*CALL)
    store.finish(*CALL, ticket, OUTPUT)
    with pytest.raises(Hold):
        store.original(*OTHER)


@pytest.mark.parametrize("bad", [
    (0, EVENT[1], 1), (True, EVENT[1], 1), (1, b"short", 0), (1, "0x" + "1"*64, 1),
    (1, EVENT[1], True), (1, EVENT[1], -1), (*EVENT[:2], 2**256), [*EVENT], b"receipt",
])
def test_invalid_references_do_not_claim_a_job(location, bad):
    db = HandoffJournal(*location)
    with pytest.raises(Hold):
        db.admit(*CALL, verified_event=bad)
    assert db.lookup(*CALL)["state"] == "unknown"


def test_not_found_can_be_followed_by_late_arrival_but_close_is_final(location):
    db = HandoffJournal(*location)
    assert db.lookup(*CALL)["state"] == "unknown"
    assert db.admit(*CALL)["state"] == "queued"
    marker = db.close_if_absent(*OTHER)
    assert marker == {"state":"closed_before_admission"}
    assert db.admit(*OTHER) == marker
    assert db.admit(*OTHER[:2], b"other request") == marker
    for op in (db.start, db.original):
        with pytest.raises(Hold):
            op(*OTHER)
    assert db.lookup(*CALL)["state"] == "queued"


def race(n, operation):
    gate = Barrier(n)

    def worker(i):
        gate.wait(timeout=15)
        return operation(i)

    with ThreadPoolExecutor(n) as pool:
        return list(pool.map(worker, range(n)))


def test_many_admissions_workers_and_sibling_claims(location):
    def register(i):
        return HandoffJournal(*location).admit(*CALL, verified_event=EVENT)

    jobs = race(8, register)
    assert jobs == [jobs[0]]*8 and jobs[0]["state"] == "queued"

    def start(i):
        try:
            return HandoffJournal(*location).start(*CALL)
        except Hold:
            return None

    assert race(8, start).count(None) == 7
    result = HandoffJournal(*location).lookup(*CALL)
    assert result == dict(jobs[0], state="started_outcome_unknown")
    assert HandoffJournal(*location).close_if_absent(*CALL) == result
    sibling = (1, EVENT[1], 2)
    results = race(8, lambda i: HandoffJournal(*location).admit(
        CALL[0], str(i).encode(), CALL[2], verified_event=sibling))
    assert results.count({"state":"event_conflict"}) == 7


def test_close_and_admit_share_one_atomic_key(location):
    def operation(i):
        db = HandoffJournal(*location)
        return (db.admit if i % 2 else db.close_if_absent)(*CALL)

    outcomes = race(8, operation)
    assert outcomes == [HandoffJournal(*location).lookup(*CALL)]*8
    assert outcomes[0]["state"] in ("queued", "closed_before_admission")


@pytest.mark.parametrize("stage", ["queued", "started_outcome_unknown", "stored"])
def test_actual_worker_termination(stage, location):
    script = """
import sys,os
from app.artifacts.agentguild_handoff import HandoffJournal
stage = sys.argv[3]
store = HandoffJournal(sys.argv[1], sys.argv[2])
args = (b'account-a', b'order-one', b'report:daily')
store.admit(*args)
if stage != 'queued':
    ticket = store.start(*args)
    if stage == 'stored':
        store.finish(*args, ticket, b'original')
os._exit(43)
"""
    result = subprocess.run([sys.executable,"-c",script,*location,stage], check=False,
                            cwd=Path(__file__).resolve().parents[1], timeout=15)
    assert result.returncode == 43
    store = HandoffJournal(*location)
    assert store.lookup(*CALL)["state"] == stage
    if stage != "queued":
        with pytest.raises(Hold):
            store.start(*CALL)
    if stage == "stored":
        assert store.original(*CALL) == b"original"
    else:
        with pytest.raises(Hold):
            store.original(*CALL)


def test_bad_input_and_storage_stop_closed(location):
    path, identity = location
    store = HandoffJournal(*location)
    for wrong in (b"", None, 123, "not bytes", bytearray(b"abc")):
        for i in range(3):
            args = list(CALL)
            args[i] = wrong
            with pytest.raises(Hold):
                store.admit(*args)
    assert store.lookup(*CALL)["state"] == "unknown"
    with pytest.raises(FileExistsError):
        HandoffJournal.create(path)
    with pytest.raises(Hold):
        HandoffJournal(path, "wrong").admit(*CALL)
    with pytest.raises(Hold):
        HandoffJournal(path.with_name("missing"), identity).admit(*CALL)
    assert not path.with_name("missing").exists()
    store.admit(*CALL)
    ticket = store.start(*CALL)
    for wrong in (b"", "result", b"x" * (MAX_RESULT + 1)):
        with pytest.raises(Hold):
            store.finish(*CALL, ticket, wrong)
    store.finish(*CALL, ticket, OUTPUT)
    with sqlite3.connect(path) as db:
        db.execute("UPDATE jobs SET result=?", (b"other",))
    db.close()
    with pytest.raises(Hold):
        store.original(*CALL)


def test_retained_fingerprint_works_without_raw_request_or_task_id(location):
    receiver = HandoffJournal(*location)
    receiver.admit(*CALL)
    ticket = receiver.start(*CALL)
    receipt = receiver.finish(*CALL, ticket, OUTPUT)
    fingerprint = sha256(CALL[2]).hexdigest()
    cold = HandoffJournal(*location)
    assert cold.lookup_digest(*CALL[:2], fingerprint) == receipt
    assert cold.original_by_digest(*CALL[:2], fingerprint) == OUTPUT
    assert cold.lookup_digest(*OTHER[:2], fingerprint) == {"state":"unknown"}
    with pytest.raises(Hold):
        cold.original_by_digest(*OTHER[:2], fingerprint)
    with pytest.raises(Hold):
        cold.original_by_digest(*CALL[:2], "0"*64)
    for bad in (fingerprint.upper(), fingerprint[1:], " " * 64, None, 10, b"0" * 64):
        for op in (cold.lookup_digest, cold.original_by_digest):
            with pytest.raises(Hold):
                op(*CALL[:2], bad)
