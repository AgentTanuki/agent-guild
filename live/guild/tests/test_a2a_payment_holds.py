"""Local A2A recovery tests. Fake facilitator and local Base receipt fixture only."""
import json

import pytest
from fastapi.testclient import TestClient

from app import a2a, a2a_x402 as agent, main, payments, x402, x402_confirm
from tests.test_a2a_x402 import _send, _payment_metadata
from tests.test_payment_recovery_no_identifier import mainnet_store, fac, _anchor
from tests.test_x402_cdp_settlement import _receipt


@pytest.fixture
def machine(mainnet_store, fac, monkeypatch):
    db = mainnet_store()
    for target in (main, agent, a2a):
        monkeypatch.setattr(target, "store", db)
    _anchor(monkeypatch)
    with TestClient(main.app) as client:
        task = _send(client, "check: fact-check").json()["result"]
        requirement = task["status"]["message"]["metadata"][agent.REQUIRED_KEY]
        submitted = _payment_metadata(requirement)
        value = int(submitted[agent.PAYLOAD_KEY]["payload"]["authorization"]["value"])
        record = _receipt(to=x402.MAINNET_TREASURY, amount=value)
        monkeypatch.setattr(x402_confirm, "_get_receipt", lambda *a, **kw: record)

        def submit():
            result = _send(client, metadata=submitted, task_id=task["id"]).json()
            assert "result" in result
            return result["result"]

        yield db, task, submitted, submit, fac, record


def metadata(task):
    return task["status"]["message"]["metadata"]


def test_same_task_keeps_one_original_signed_receipt(machine):
    db, task, submitted, submit, fac, record = machine
    first = submit()
    assert first["status"]["state"] == "completed"
    original = metadata(first)[agent.RECEIPTS_KEY]
    assert len(original) == 1 and original[0]["success"]
    assert "offer-receipt" in original[0]["extensions"]
    for i in range(2):
        again = submit()
        assert len(fac.settle_calls) == 1
        assert again["artifacts"] == first["artifacts"]
        assert len(metadata(again)[agent.RECEIPTS_KEY]) == 1
        assert metadata(again)[agent.RECEIPTS_KEY] == original
        assert db.x402_task_get(task["id"])["receipts"] == original


def test_delayed_observation_stays_unresolved(machine, monkeypatch):
    db, task, submitted, submit, fac, record = machine
    monkeypatch.setattr(x402_confirm, "_get_receipt", lambda *a, **kw: None)
    held = submit()
    assert len(fac.settle_calls) == 1
    before = db.x402_task_get(task["id"])
    assert before["receipts"] == []
    assert metadata(held)[agent.RECEIPTS_KEY] == []
    assert held["status"]["state"] == "working"
    assert metadata(held)[agent.STATUS_KEY] == "payment-submitted"
    assert agent.ERROR_KEY not in metadata(held)
    assert "artifacts" not in held
    monkeypatch.setattr(x402_confirm, "_get_receipt", lambda *a, **kw: record)
    paid = submit()
    assert paid["status"]["state"] == "completed"
    assert len(metadata(paid)[agent.RECEIPTS_KEY]) == 1
    assert len(fac.settle_calls) == 1


def fresh(submitted):
    from copy import deepcopy
    import uuid
    value = deepcopy(submitted)
    auth = value[agent.PAYLOAD_KEY]["payload"]["authorization"]
    auth["nonce"] = "0x" + uuid.uuid4().hex + uuid.uuid4().hex
    return value


def resubmit(task, value):
    return agent.handle_payment_submission({"taskId": task["id"], "metadata": value})


@pytest.mark.parametrize("phase", ["unknown", "paid", "lost_task_update"])
def test_one_task_rejects_replacement_when_transfer_is_possible(machine, monkeypatch, phase):
    db, task, submitted, submit, fac, record = machine
    if phase == "unknown":
        monkeypatch.setattr(x402_confirm, "_get_receipt", lambda *a, **kw: None)
    if phase == "lost_task_update":
        update = db.x402_task_update
        def interrupted(t, **fields):
            if fields.get("status") == "payment-completed":
                raise RuntimeError("lost update")
            return update(t, **fields)
        monkeypatch.setattr(db, "x402_task_update", interrupted)
        with pytest.raises(RuntimeError, match="lost update"):
            resubmit(task, submitted)
        monkeypatch.setattr(db, "x402_task_update", update)
    else:
        submit()
    assert len(fac.settle_calls) == 1
    different = resubmit(task, fresh(submitted))
    assert len(fac.settle_calls) == 1
    assert "artifacts" not in different
    assert different["_a2a_x402_data"]["code"] == "TASK_PAYMENT_CONFLICT"
    assert agent.RECEIPTS_KEY not in different["_a2a_x402_data"]
    assert different["_a2a_x402_data"][agent.RECOVERY_KEY]["hold_new_signatures"] is True
    monkeypatch.setattr(x402_confirm, "_get_receipt", lambda *a, **kw: record)
    restored = submit()
    assert len(fac.settle_calls) == 1
    assert restored["status"]["state"] == "completed"
    assert len(metadata(restored)[agent.RECEIPTS_KEY]) == 1
    assert metadata(restored)[agent.RECEIPTS_KEY][0]["extensions"]["offer-receipt"]
    assert db.x402_task_get(task["id"])["receipts"] == metadata(restored)[agent.RECEIPTS_KEY]


def test_racing_workers_cannot_replace_an_in_flight_submission(machine, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    db, task, submitted, submit, fac, record = machine
    entered, release = Event(), Event()
    settle = fac.settle

    def pause(*args, **kw):
        entered.set()
        assert release.wait(10)
        return settle(*args, **kw)

    monkeypatch.setattr(fac, "settle", pause)
    with ThreadPoolExecutor(max_workers=8) as pool:
        buyer = pool.submit(resubmit, task, submitted)
        try:
            assert entered.wait(5)
            pending = db.x402_task_get(task["id"])
            assert pending["status"] == "payment-submitted" and pending["bound_payment"]
            assert submitted[agent.PAYLOAD_KEY]["payload"]["signature"] not in json.dumps(pending)
            jobs = [pool.submit(resubmit, task, submitted if i < 3 else fresh(submitted))
                    for i in range(7)]
            results = [j.result(timeout=5) for j in jobs]
            for original in results[:3]:
                m = metadata(original)
                assert m[agent.STATUS_KEY] == "payment-submitted"
                assert m[agent.RECEIPTS_KEY] == []
                assert m[agent.RECOVERY_KEY]["reason"] == "payment_identifier_in_flight"
                assert agent.ERROR_KEY not in m
            for other in results[3:]:
                assert other["_a2a_x402_data"]["code"] == "TASK_PAYMENT_CONFLICT"
        finally:
            release.set()
        first = buyer.result(timeout=5)
    assert first["status"]["state"] == "completed"
    assert len(fac.settle_calls) == 1
    assert metadata(submit())[agent.REPLAY_KEY] is True


@pytest.mark.parametrize("delayed", [False, True])
def test_durable_binding_survives_restart(machine, mainnet_store, monkeypatch, delayed):
    db, task, submitted, submit, fac, record = machine
    if delayed:
        monkeypatch.setattr(x402_confirm, "_get_receipt", lambda *a, **kw: None)
    before = submit()
    assert before["status"]["state"] == ("working" if delayed else "completed")
    disk = mainnet_store()
    for target in (main, agent, a2a):
        monkeypatch.setattr(target, "store", disk)
    assert disk.x402_task_get(task["id"]) == db.x402_task_get(task["id"])
    conflict = resubmit(task, fresh(submitted))
    assert conflict["_a2a_x402_data"]["code"] == "TASK_PAYMENT_CONFLICT"
    monkeypatch.setattr(x402_confirm, "_get_receipt", lambda *a, **kw: record)
    after = submit()
    assert after["status"]["state"] == "completed"
    assert len(metadata(after)[agent.RECEIPTS_KEY]) == 1
    assert len(fac.settle_calls) == 1
    if not delayed:
        assert metadata(after)[agent.RECEIPTS_KEY] == metadata(before)[agent.RECEIPTS_KEY]


def test_crash_before_binding_means_no_charge(machine, monkeypatch):
    db, task, submitted, submit, fac, record = machine
    save = db._save
    def interrupted():
        if db.x402_task_get(task["id"])["bound_payment"]:
            raise OSError("simulated write interruption")
        return save()
    monkeypatch.setattr(db, "_save", interrupted)
    with pytest.raises(OSError, match="write interruption"):
        resubmit(task, submitted)
    assert not fac.settle_calls
    assert db.x402_task_get(task["id"])["bound_payment"] == ""
    monkeypatch.setattr(db, "_save", save)
    assert submit()["status"]["state"] == "completed"
    assert len(fac.settle_calls) == 1


def test_transport_loss_is_not_a_failed_settlement(machine, monkeypatch):
    db, task, submitted, submit, fac, record = machine
    def interrupted(*args, **kw):
        raise TimeoutError("synthetic-private-value")
    monkeypatch.setattr(fac, "settle", interrupted)
    response = submit()
    meta = metadata(response)
    assert response["status"]["state"] == "working"
    assert meta[agent.RECEIPTS_KEY] == [] and agent.ERROR_KEY not in meta
    advice = meta[agent.RECOVERY_KEY]
    assert advice["reason"] == "settlement_state_unknown"
    assert advice["authorizes_payment"] is advice["authorizes_replay"] is False
    assert advice["hold_new_signatures"] is True
    assert "synthetic-private-value" not in json.dumps(response)
    assert submitted[agent.PAYLOAD_KEY]["payload"]["signature"] not in json.dumps(response)
    assert advice["cost_credits"] == 0
    assert advice["a2a_skill"] == "guild.recover"
    assert advice["server"] == "io.github.AgentTanuki/x402-payment-recovery"
    assert advice["tool"] == "guild_x402_reconcile"
    with TestClient(main.app) as client:
        check = client.post(advice["free_check"].split()[1], json=advice["example"])
        assert check.status_code == 200 and check.json()["cost_credits"] == 0
        text = json.dumps({"skill": advice["a2a_skill"], "args": advice["example"]})
        reply = _send(client, text).json()["result"]
        assert json.loads(reply["parts"][0]["text"]) == check.json()


def test_completed_legacy_task_allows_only_exact_retrieval(machine):
    db, task, submitted, submit, fac, record = machine
    original = submit()
    old = db.x402_task_get(task["id"])
    del old["bound_payment"]
    db.x402_task_create(old)
    assert metadata(submit())[agent.RECEIPTS_KEY] == metadata(original)[agent.RECEIPTS_KEY]
    assert "_a2a_x402_error" in resubmit(task, fresh(submitted))
    assert len(fac.settle_calls) == 1


def test_reject_mismatched_submission_via_rpc_without_disclosing_original(machine):
    db, task, submitted, submit, fac, record = machine
    original = submit()
    prior_receipts = metadata(original)[agent.RECEIPTS_KEY]
    with TestClient(main.app) as client:
        response = _send(client, metadata=fresh(submitted), task_id=task["id"])
    error = response.json()["error"]
    assert error["code"] == -32602
    assert error["data"]["code"] == "TASK_PAYMENT_CONFLICT"
    assert error["data"][agent.RECOVERY_KEY]["hold_new_signatures"] is True
    assert "no-store" in response.headers["Cache-Control"]
    assert prior_receipts[0]["transaction"] not in response.text
    assert db.x402_task_get(task["id"])["receipts"] == prior_receipts
    assert len(fac.settle_calls) == 1


def test_keep_uncertain_task_until_original_charge_can_be_resolved(machine, monkeypatch):
    db, task, submitted, submit, fac, record = machine
    monkeypatch.setattr(x402_confirm, "_get_receipt", lambda *a, **kw: None)
    assert submit()["status"]["state"] == "working"
    pending = db.x402_task_get(task["id"])
    db.x402_gc(now=pending["created_at_epoch"] + 90 * 86400)
    assert db.x402_task_get(task["id"]) == pending
    monkeypatch.setattr(x402_confirm, "_get_receipt", lambda *a, **kw: record)
    assert submit()["status"]["state"] == "completed"
    assert len(fac.settle_calls) == 1


def test_old_unconfirmed_task_resumes_only_durable_authorization(machine, monkeypatch):
    db, task, submitted, submit, fac, record = machine
    old = db.x402_task_get(task["id"])
    del old["bound_payment"]
    monkeypatch.setattr(x402_confirm, "_get_receipt", lambda *a, **kw: None)
    assert submit()["status"]["state"] == "working"
    db.x402_task_create(old)
    assert "_a2a_x402_error" in resubmit(task, fresh(submitted))
    monkeypatch.setattr(x402_confirm, "_get_receipt", lambda *a, **kw: record)
    assert submit()["status"]["state"] == "completed"
    assert len(fac.settle_calls) == 1


def test_prior_unbound_quote_is_not_proof_that_nothing_was_paid(machine):
    db, task, submitted, submit, fac, record = machine
    old = db.x402_task_get(task["id"])
    del old["bound_payment"]
    db.x402_task_create(old)
    assert "_a2a_x402_error" in resubmit(task, submitted)
    assert not fac.settle_calls


def test_invalid_quote_leaves_slot_available_and_has_no_receipt(machine):
    db, task, submitted, submit, fac, record = machine
    invalid = fresh(submitted)
    invalid[agent.PAYLOAD_KEY]["payload"]["authorization"]["value"] = "private-invalid-input"
    result = resubmit(task, invalid)
    assert metadata(result)[agent.ERROR_KEY] == "INVALID_AMOUNT"
    assert metadata(result)[agent.RECEIPTS_KEY] == []
    assert "private-invalid-input" not in json.dumps(result)
    assert not fac.settle_calls
    assert not db.x402_task_get(task["id"])["bound_payment"]
    paid = submit()
    assert len(fac.settle_calls) == 1 and paid["status"]["state"] == "completed"
    for malformed in (None, {"x402Version": 1, "network": "private-invalid-input"},
                      {"x402Version": 2, "payload": "private-invalid-input"}):
        response = resubmit(task, {agent.PAYLOAD_KEY: malformed})
        assert metadata(response)[agent.RECEIPTS_KEY] == []
        assert "private-invalid-input" not in json.dumps(response)
        assert "artifacts" not in response
    assert len(fac.settle_calls) == 1


def test_actual_negative_response_is_recorded_once(machine, monkeypatch):
    db, task, submitted, submit, fac, record = machine
    monkeypatch.setattr(fac, "settle_ok", False)
    failed = submit()
    receipts = metadata(failed)[agent.RECEIPTS_KEY]
    assert failed["status"]["state"] == "failed"
    assert len(receipts) == 1 and receipts[0]["success"] is False
    assert db.x402_task_get(task["id"])["receipts"] == receipts
    assert "_a2a_x402_error" in resubmit(task, fresh(submitted))
    assert len(fac.settle_calls) == 1


def test_damaged_header_cannot_mint_or_append_another_receipt(machine, monkeypatch):
    db, task, submitted, submit, fac, record = machine
    first = submit()
    get = db.x402_payment_id_get
    monkeypatch.setattr(db, "x402_payment_id_get",
                        lambda pid: {**get(pid), "settle_header": "invalid"})
    result = submit()
    assert metadata(result)[agent.UNAVAILABLE_KEY] is True
    assert metadata(result)[agent.RECOVERY_KEY]["hold_new_signatures"] is True
    assert metadata(result)[agent.RECEIPTS_KEY] == metadata(first)[agent.RECEIPTS_KEY]
    assert len(fac.settle_calls) == 1


def test_missing_task_is_never_recreated_or_echoed(machine):
    db, task, submitted, submit, fac, record = machine
    response = agent.handle_payment_submission(
        {"taskId": "private-invalid-input", "metadata": submitted})
    assert "_a2a_x402_error" in response and not fac.settle_calls
    assert "private-invalid-input" not in json.dumps(response)
