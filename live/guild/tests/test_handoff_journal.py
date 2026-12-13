"""Receiver crash and contention tests. No seller, chain, credential or payment."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
from threading import Barrier

import pytest

from app.artifacts.agentguild_handoff import (
    HandoffJournal, Hold, MAX_RESULT, compare_event_reuse, pin_admission, rehearsal,
    verify_conflict, verify_result,
)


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
    conflict = sha256(("agent-guild/handoff-conflict/v1\n" + first["binding_receipt_id"]
                       + "\n" + sha256(CHANGED[2]).hexdigest()).encode()).hexdigest()
    refusal = {"state": "request_conflict", "task_id": first["task_id"],
               "binding_receipt_id": first["binding_receipt_id"], "conflict_id": conflict,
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


def make_proof(location):
    s = HandoffJournal(*location)
    first = s.admit(*CALL, verified_event=EVENT)
    fields = dict(principal=CALL[0], operation=CALL[1], original=CALL[2])
    pin = pin_admission(first, **fields)
    ticket = s.start(*CALL)
    assert s.lookup(*CALL)["binding_receipt_id"] == pin
    result = s.finish(*CALL, ticket, OUTPUT)
    conflict = HandoffJournal(*location).admit(*CHANGED, verified_event=EVENT)
    return first, dict(fields, pinned_binding=pin), result, conflict


def test_local_receipts_use_the_first_binding_and_fix_exact_bytes(location):
    entry, args, result, conflict = make_proof(location)
    assert entry["binding_receipt_id"] == result["binding_receipt_id"] == conflict["binding_receipt_id"]
    assert verify_conflict(conflict, presented=CHANGED[2], **args)
    assert verify_result(result, result=OUTPUT, pinned_result=result["result_receipt_id"], **args)
    for record in (entry, result, conflict):
        assert all(private not in str(record).encode() for private in (*CALL, CHANGED[2], OUTPUT))
        for k in record:
            with pytest.raises(Hold):
                bad = dict(record, **{k: "0" * len(record[k])})
                if record is entry:
                    pin_admission(bad, **{k:v for k,v in args.items() if k!="pinned_binding"})
                elif record is result:
                    verify_result(bad, result=OUTPUT, **args)
                else:
                    verify_conflict(bad, presented=CHANGED[2], **args)
    with pytest.raises(Hold):
        verify_conflict(conflict, presented=CHANGED[2]+b"\n", **args)
    with pytest.raises(Hold):
        verify_conflict(conflict, presented=CALL[2], **args)
    with pytest.raises(Hold):
        verify_result(result, result=OUTPUT+b"\x00", **args)
    with pytest.raises(Hold):
        verify_result(result, result=OUTPUT, pinned_result="f"*64, **args)
    with pytest.raises(Hold):
        pin_admission(result, principal=CALL[0], operation=CALL[1], original=CALL[2])


@pytest.mark.parametrize("change", [
    {"principal":b"other-tenant"}, {"operation":b"other-key"}, {"original":CHANGED[2]},
    {"pinned_binding":"0"*64}, {"pinned_binding":None}, {"pinned_binding":True},
    {"pinned_binding":"A"*64}, {"original":b""},
])
def test_wrong_local_identity_or_pin_cannot_validate(location, change):
    entry,args,result,conflict = make_proof(location)
    wrong = dict(args, **change)
    with pytest.raises(Hold):
        verify_result(result, result=OUTPUT, **wrong)
    with pytest.raises(Hold):
        verify_conflict(conflict, presented=CHANGED[2], **wrong)


def test_rebuilt_consistent_receipts_cannot_replace_separately_pinned_values(location, tmp_path):
    entry,args,result,conflict = make_proof(location)
    other = tmp_path / "elsewhere.db"
    other_entry,other_args,other_result,other_conflict = make_proof((other,HandoffJournal.create(other)))
    assert other_entry["task_id"] != entry["task_id"]
    assert verify_result(other_result, result=OUTPUT, **other_args)
    assert verify_conflict(other_conflict, presented=CHANGED[2], **other_args)
    with pytest.raises(Hold):
        verify_conflict(other_conflict, presented=CHANGED[2], **args)
    with pytest.raises(Hold):
        verify_result(other_result, result=OUTPUT, **args)
    # Consistency by itself cannot distinguish a newly fabricated output and digest.
    substitute = b"different output"
    sha = sha256(substitute).hexdigest()
    rid = sha256(("agent-guild/handoff-result/v1\n" + args["pinned_binding"] + "\n" + sha).encode()).hexdigest()
    replaced = dict(result, result_sha256=sha, result_receipt_id=rid)
    assert verify_result(replaced, result=substitute, **args)
    with pytest.raises(Hold):
        verify_result(replaced, result=substitute, pinned_result=result["result_receipt_id"], **args)


def test_external_reader_can_recompute_refusal_from_v1_wire_fields_only():
    trace = rehearsal()
    assert trace == rehearsal()
    rows = trace["inputs"]
    def h(value):
        return sha256(value.encode("utf-8")).hexdigest()
    assert trace["verification"]["changed_fields"] == ["period"]
    admitted = rows["admitted"]
    assert admitted == rows["after_lost_reply"]
    changed = rows["changed_request"]
    for k in ("caller_utf8", "operation_key_utf8"):
        assert changed[k] == admitted[k]
    assert [k for k in admitted["fields"] if changed["fields"][k] != admitted["fields"][k]] == ["period"]
    for row in rows.values():
        assert row["request_utf8"] == row["fields"]["method"] + ":" + row["fields"]["period"]
    original, presented = map(lambda r: h(r["request_utf8"]), (admitted,changed))
    assert original != presented
    task = trace["admitted"]["task_id"]
    binding = h("\n".join(["agent-guild/handoff-binding/v1",h(admitted["caller_utf8"]),
                            h(admitted["operation_key_utf8"]), task, original]))
    assert binding == "d979f5c9b80945361359c1a14ee062b60df9206977f8bbc6e85e649158b2c291"
    for name in ("admitted","before_finish","after_lost_reply","changed_request"):
        assert trace[name]["binding_receipt_id"] == binding
        assert trace[name]["task_id"] == task and trace[name]["bound_sha256"] == original
    refused = trace["changed_request"]
    assert refused["presented_sha256"] == presented
    assert refused["conflict_id"] == h("\n".join(["agent-guild/handoff-conflict/v1",binding,presented]))
    result = trace["after_lost_reply"]
    assert result["result_sha256"] == h(trace["recovered_bytes_utf8"])
    assert result["result_receipt_id"] == h("\n".join(["agent-guild/handoff-result/v1",binding,result["result_sha256"]]))
    assert trace["controls"] == {"other_caller":{"state":"unknown"},"other_key":{"state":"unknown"},
                                 "same_request": result}


@pytest.mark.skipif(not shutil.which("node"), reason="independent reader requires Node.js")
def test_node_verifier_rejects_mutated_public_inputs(tmp_path):
    verifier = Path(__file__).resolve().parents[3] / "verifiers" / "verify_handoff.mjs"
    sample = tmp_path / "synthetic.json"

    def check(trace):
        sample.write_text(json.dumps(trace))
        return subprocess.run(["node", str(verifier), str(sample)], capture_output=True, timeout=10)

    result = check(rehearsal())
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["internally_consistent"] and report["execution_verified"] is False
    for path in [("admitted","binding_receipt_id"), ("changed_request","task_id"),
                 ("inputs","changed_request","caller_utf8"),
                 ("inputs","changed_request","operation_key_utf8"),
                 ("inputs","changed_request","fields","period"),
                 ("inputs","changed_request","request_utf8"),
                 ("changed_request","presented_sha256"), ("changed_request","conflict_id"),
                 ("after_lost_reply","result_receipt_id"), ("recovered_bytes_utf8",)]:
        root = row = rehearsal()
        for key in path[:-1]:
            row = row[key]
        row[path[-1]] += "!"
        assert check(root).returncode != 0, path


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


def test_local_event_pin_links_one_original_order_and_a_distinct_proposed_key(location):
    first,args,recorded,_ = make_proof(location)
    journal = HandoffJournal(*location)
    before = location[0].read_bytes()
    binding = args["pinned_binding"]
    pinned = journal.pin_allocation(*CALL, pinned_binding=binding, verified_event=EVENT)
    def h(b):
        return sha256(b).hexdigest()
    event = h(bytes.fromhex("00"*30+"2105") + b"\x01"*32 + b"\0"*32)
    assert pinned == h(("agent-guild/handoff-allocation/v1\n" + binding + "\n" + event).encode())
    second = b"next"
    check = dict(args, admission=first, pinned_allocation=pinned, other_operation=second,
                 other_request=CALL[2], proposed_event=EVENT)
    actual = compare_event_reuse(**check)
    expected = h("\n".join(["agent-guild/handoff-event-reuse/v1",pinned,h(CALL[0]),
                             h(second),h(CALL[2])]).encode())
    assert actual == {"decision":"hold_event_reuse","comparison_id":expected}
    # An order key and request both contribute. Neither variant allocates a job.
    for field in ("other_request","other_operation"):
        variant = compare_event_reuse(**{**check,field:b"changed"})
        assert variant["decision"] == actual["decision"] and variant["comparison_id"] != expected
    for field,value in [("pinned_allocation","0"*64),("pinned_binding","0"*64),
                        ("principal",OTHER[0]),("operation",second),("original",CHANGED[2]),
                        ("admission",recorded),("admission",dict(first,task_id="0"*32)),
                        ("other_operation",CALL[1]),("other_request",b""),
                        ("other_request","string"),("proposed_event",None),
                        ("proposed_event",(1,EVENT[1],0)),("proposed_event",(*EVENT[:2],1)),
                        ("proposed_event",(8453,b"\x02"*32,0))]:
        with pytest.raises(Hold):
            compare_event_reuse(**{**check,field:value})
    assert journal.lookup(CALL[0], second, CALL[2]) == {"state":"unknown"}
    assert journal.lookup(*CALL) == recorded
    assert location[0].read_bytes() == before


def test_event_allocation_pin_never_finds_another_account_or_a_missing_event(location):
    journal = HandoffJournal(*location)
    first = journal.admit(*CALL, verified_event=EVENT)
    pin = first["binding_receipt_id"]
    free = journal.admit(*OTHER)
    closed = (CALL[0],b"closed",CALL[2])
    journal.close_if_absent(*closed)
    unknown = (CALL[0],b"missing",CALL[2])
    for call,code,event in [(CALL,pin,None), (CALL,pin,(*EVENT[:2],1)),
                            (CALL,"a"*64,EVENT),(OTHER,pin,EVENT),
                            (OTHER,free["binding_receipt_id"],None),(CHANGED,pin,EVENT),
                            (unknown,pin,EVENT),(closed,pin,EVENT)]:
        with pytest.raises(Hold, match="no matching allocation"):
            journal.pin_allocation(*call, pinned_binding=code, verified_event=event)
    # Even a collision reveals no linkage, digest or task of the other caller.
    assert journal.admit(b"new",*CALL[1:],verified_event=EVENT) == {"state":"event_conflict"}
    assert journal.admit(*unknown,verified_event=EVENT) == {"state":"event_conflict"}
    assert journal.lookup(*unknown) == {"state":"unknown"}
    assert journal.lookup(*CALL) == first


@pytest.mark.skipif(not shutil.which("node"), reason="independent reader requires Node.js")
def test_event_reader_checks_archived_bytes_inputs_and_derived_comparison(tmp_path):
    verifier = Path(__file__).resolve().parents[3] / "verifiers" / "verify_event_reuse.mjs"
    fixture = tmp_path / "synthetic.json"
    archive = tmp_path / "evidence.json"
    doc = rehearsal(event_check=True)
    raw = (verifier.parent / "handoff" / (doc["example_sha256"]+".json")).read_bytes()
    archive.write_bytes(raw)

    def check(item):
        fixture.write_text(json.dumps(item))
        return subprocess.run(["node", str(verifier), str(fixture), str(archive)],
                              capture_output=True, timeout=10)
    assert doc == rehearsal(event_check=True)
    proof = check(doc)
    assert proof.returncode == 0, proof.stderr
    report = json.loads(proof.stdout)
    assert report["same_allocation"] and not report["changed_log_matches"]
    assert not any(report[k+"_verified"] for k in ("refusal","execution","delivery","settlement"))
    for path in ["example_sha256","first.event.transaction_hex","second.event.log_index",
                 "first.event.chain_id","first.admission.binding_receipt_id","allocation_id",
                 "second.caller_utf8","second.operation_key_utf8","second.request_utf8",
                 "comparison.decision","comparison.comparison_id","control.changed_event.log_index",
                 "control.same_allocation","authorizes_payment","authorizes_replay",
                 "verification.comparison_id","observed_in_rehearsal.response.state"]:
        trial = row = rehearsal(event_check=True)
        *labels,last = path.split(".")
        for label in labels:
            row = row[label]
        row[last] = "tampered"
        assert check(trial).returncode != 0, path
    archive.write_bytes(b" " + raw[1:])
    assert check(doc).returncode != 0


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
