"""An A2A 0.3 Task needs a context and every status Message needs its own id."""
from uuid import UUID

from app import a2a_x402, x402_confirm
from tests.test_a2a_payment_holds import machine, metadata
from tests.test_payment_recovery_no_identifier import fac, mainnet_store


def _check_status(task, state):
    assert task["kind"] == "task"
    assert task["status"]["state"] == state
    assert isinstance(task["id"], str) and task["id"]
    assert isinstance(task["contextId"], str) and task["contextId"]
    message = task["status"]["message"]
    assert message["kind"] == "message" and message["role"] == "agent"
    assert message["taskId"] == task["id"]
    assert message["contextId"] == task["contextId"]
    assert UUID(message["messageId"]).version == 4
    return message["messageId"]


def test_quote_hold_completion_and_replay_share_one_context(machine, monkeypatch):
    _, quote, _, submit, facilitator, receipt = machine
    monkeypatch.setattr(x402_confirm, "_get_receipt", lambda *a, **kw: None)
    hold = submit()
    monkeypatch.setattr(x402_confirm, "_get_receipt", lambda *a, **kw: receipt)
    completed = submit()
    replay = submit()
    replies = [quote, hold, completed, replay]
    states = ["input-required", "working", "completed", "completed"]
    assert len({_check_status(t, s) for t, s in zip(replies, states)}) == 4
    assert len({t["contextId"] for t in replies}) == 1
    assert len({t["id"] for t in replies}) == 1
    assert "artifacts" not in hold
    assert completed["artifacts"] == replay["artifacts"]
    key = a2a_x402.RECEIPTS_KEY
    assert metadata(completed)[key] == metadata(replay)[key]
    assert len(facilitator.settle_calls) == 1


def test_decline_keeps_the_quoted_context(machine, monkeypatch):
    _, quote, _, submit, facilitator, _ = machine
    monkeypatch.setattr(facilitator, "settle_ok", False)
    failed = submit()
    assert _check_status(quote, "input-required") != _check_status(failed, "failed")
    assert failed["contextId"] == quote["contextId"]
    assert failed["id"] == quote["id"]
    assert "artifacts" not in failed


def test_legacy_tasks_can_resume_without_saved_contexts():
    first = a2a_x402._hold_task("x402task_one", "pending", [])
    other = a2a_x402._hold_task("x402task_two", "pending", [])
    later = a2a_x402._hold_task("x402task_one", "pending", [])
    assert _check_status(first, "working") != _check_status(later, "working")
    assert first["contextId"] == later["contextId"] != other["contextId"]
