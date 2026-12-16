"""Status polling stays on the original order, with one read at a time."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import sqlite3
from threading import Barrier

import pytest
from app.artifacts import agentguild_status as api

SDK = Path(__file__).resolve().parents[3] / "sdk" / "agentguild_status.py"
TARGET = (b"sample-private-intent", b"validated-seller-principal-order-lookup")
POLICY = dict(verified_free_read=True, payment_disabled=True, redirects_disabled=True)
SECOND = 1_000_000_000
START = 1_800_000_000


@pytest.fixture
def setup(tmp_path, monkeypatch):
    path = tmp_path / "workers #1?.sqlite"
    identity = api.StatusJournal.create(path)
    t = [START * SECOND + SECOND // 2]
    monkeypatch.setattr(api, "_now", lambda: t[0])
    j = api.StatusJournal(path, identity)
    j.watch(*TARGET, max_reads=3, min_interval=5, deadline=START+60)
    return j, t, path, identity


def test_exact_source_and_local_only(setup):
    j, _, path, _ = setup
    assert Path(api.__file__).read_bytes() == SDK.read_bytes()
    ticket = j.claim(*TARGET, **POLICY)
    assert len(ticket) == 32
    assert path.stat().st_mode & 0o077 == 0
    for label in [*TARGET, ticket]:
        assert label not in path.read_bytes()
    with pytest.raises(FileExistsError):
        api.StatusJournal.create(path)


@pytest.mark.parametrize("field", list(POLICY))
@pytest.mark.parametrize("bad", [False, "true", 1, None, []])
def test_no_slot_for_paid_unknown_or_auto_clients(setup, field, bad):
    j, *_ = setup
    with pytest.raises(api.Hold):
        j.claim(*TARGET, **{**POLICY, field: bad})
    assert j.inspect(*TARGET)["reads"] == 0


def test_one_concurrent_claim_and_cold_inspect(setup):
    j, _, path, identity = setup
    barrier = Barrier(8)

    def worker(_):
        local = api.StatusJournal(path, identity)
        barrier.wait(timeout=15)
        try:
            return local.claim(*TARGET, **POLICY)
        except api.Hold:
            return None

    with ThreadPoolExecutor(max_workers=8) as pool:
        winner, = [v for v in pool.map(worker, range(8)) if v is not None]
    snapshot = j.inspect(*TARGET)
    assert snapshot == dict(state="in_flight", reads=1, max_reads=3, deadline=START+60,
                            next_check_at=None, authorizes_payment=False, authorizes_replay=False)
    j.record(*TARGET, winner, outcome="verified_result")
    assert api.StatusJournal(path, identity).inspect(*TARGET)["state"] == "verified_result"


def test_minimum_and_seller_wait_and_finite_cap(setup):
    j, clock, *_ = setup
    for delay in [0, 13, 2]:
        ticket = j.claim(*TARGET, **POLICY)
        j.record(*TARGET, ticket, outcome="pending", retry_after_seconds=delay)
        with pytest.raises(api.Hold):
            j.record(*TARGET, ticket, outcome="inconclusive")
        before = j.inspect(*TARGET)
        wait = max(5, delay)
        if before["reads"] < 3:
            assert before["next_check_at"] == clock[0] // SECOND + wait + 1
        clock[0] += wait * SECOND - 1
        with pytest.raises(api.Hold):
            j.claim(*TARGET, **POLICY)
        clock[0] += 1
    assert j.inspect(*TARGET)["state"] == "limit_reached"
    with pytest.raises(api.Hold):
        j.claim(*TARGET, **POLICY)


@pytest.mark.parametrize("outcome", ["verified_result", "payment_required", "redirect",
                                    "conflict", "inconclusive", "failed"])
def test_no_implicit_reopening(setup, outcome):
    j, t, path, identity = setup
    ticket = j.claim(*TARGET, **POLICY)
    j.record(*TARGET, ticket, outcome=outcome)
    t[0] += 42 * SECOND
    other = api.StatusJournal(path, identity)
    status = other.inspect(*TARGET)
    assert status["state"] == outcome and status["next_check_at"] is None
    with pytest.raises(api.Hold):
        other.claim(*TARGET, **POLICY)
    with pytest.raises(api.Hold):
        other.watch(*TARGET, min_interval=1, deadline=START+100, max_reads=40)


def test_lost_worker_has_no_takeover(setup):
    j, t, path, identity = setup
    j.claim(*TARGET, **POLICY)
    for shift in (59, 6000):
        t[0] = (START + shift) * SECOND
        other = api.StatusJournal(path, identity)
        with pytest.raises(api.Hold):
            other.claim(*TARGET, **POLICY)
        assert other.inspect(*TARGET)["state"] == "in_flight"


def test_read_binding_and_wrong_or_replayed_ticket(setup):
    j, t, *_ = setup
    ticket = j.claim(*TARGET, **POLICY)
    other = (b"another-order", b"another-binding")
    j.watch(*other, max_reads=2, min_interval=1, deadline=START+10)
    different = j.claim(*other, **POLICY)
    for pair, wrong in [((TARGET[0], other[1]), ticket), (other, ticket), (TARGET, different)]:
        with pytest.raises(api.Hold):
            j.record(*pair, wrong, outcome="verified_result")
    j.record(*TARGET, ticket, outcome="pending", retry_after_seconds=1)
    t[0] += 5 * SECOND
    fresh = j.claim(*TARGET, **POLICY)
    with pytest.raises(api.Hold):
        j.record(*TARGET, ticket, outcome="verified_result")
    j.record(*TARGET, fresh, outcome="payment_required")
    assert j.inspect(*other)["state"] == "in_flight"


@pytest.mark.parametrize("target", [(b"another", TARGET[1]), (TARGET[0], b"changed"), (b"", b"other"),
                                  (b"new", None), ("new", b"bytes")])
def test_no_alias_or_destination_swap(setup, target):
    j, *_ = setup
    with pytest.raises(api.Hold):
        j.watch(*target, max_reads=1, min_interval=10, deadline=START+35)
    with pytest.raises(api.Hold):
        j.claim(*target, **POLICY)


def test_journal_identity_pin_and_missing_file(setup):
    j, _, path, identity = setup
    other = path.with_name("replacement.sqlite")
    foreign = api.StatusJournal.create(other)
    for file, key in ((path, foreign), (other, identity), (path.with_name("lost.sqlite"), identity)):
        with pytest.raises(api.Hold):
            api.StatusJournal(file, key).claim(*TARGET, **POLICY)
    assert not path.with_name("lost.sqlite").exists()
    assert j.inspect(*TARGET)["reads"] == 0


@pytest.mark.parametrize("delay", [True, -1, 2**32, None, 1.0, "3"])
def test_invalid_retry_after_does_not_reopen(setup, delay):
    j, t, *_ = setup
    ticket = j.claim(*TARGET, **POLICY)
    with pytest.raises(api.Hold):
        j.record(*TARGET, ticket, outcome="pending", retry_after_seconds=delay)
    t[0] += 10 * SECOND
    assert j.inspect(*TARGET)["state"] == "in_flight"
    with pytest.raises(api.Hold):
        j.claim(*TARGET, **POLICY)


@pytest.mark.parametrize("bad", [{"max_reads": True}, {"max_reads": 0}, {"max_reads": 1025},
                                 {"min_interval": 0}, {"min_interval": 86401}, {"deadline": START},
                                 {"deadline": 2**32}, {"initial_wait": -1}, {"initial_wait": 60}])
def test_plan_bounds(setup, bad):
    j, *_ = setup
    args = dict(max_reads=4, min_interval=5, deadline=START+60)
    with pytest.raises(api.Hold):
        j.watch(b"next", b"other", **{**args, **bad})


def test_first_wait_and_deadline(setup):
    j, t, *_ = setup
    target = (b"other", b"second")
    j.watch(*target, min_interval=1, max_reads=2, deadline=START+40, initial_wait=10)
    with pytest.raises(api.Hold):
        j.claim(*target, **POLICY)
    t[0] += 10 * SECOND
    token = j.claim(*target, **POLICY)
    j.record(*target, token, outcome="pending", retry_after_seconds=30)
    assert j.inspect(*target)["state"] == "deadline"
    t[0] = (START + 60) * SECOND
    assert j.inspect(*TARGET)["state"] == "deadline"
    with pytest.raises(api.Hold):
        j.claim(*TARGET, **POLICY)


def test_bad_observation_and_reversed_clock(setup):
    j, t, *_ = setup
    ticket = j.claim(*TARGET, **POLICY)
    for fields in [dict(outcome=200), dict(outcome="paid"), dict(outcome="failed", retry_after_seconds=0)]:
        with pytest.raises(api.Hold):
            j.record(*TARGET, ticket, **fields)
    t[0] -= SECOND
    with pytest.raises(api.Hold):
        j.record(*TARGET, ticket, outcome="verified_result")
    with pytest.raises(api.Hold):
        j.inspect(*TARGET)


@pytest.mark.parametrize("mode", ["DELETE", "WAL"])
def test_snapshot_during_uncommitted_write(setup, mode):
    j, _, path, _ = setup
    ticket = j.claim(*TARGET, **POLICY)
    with closing(sqlite3.connect(path)) as writer:
        assert writer.execute("PRAGMA journal_mode=" + mode).fetchone()[0] == mode.lower()
        writer.execute("BEGIN IMMEDIATE")
        try:
            writer.execute("UPDATE lookups SET state='failed', claim=NULL")
            state = j.inspect(*TARGET)
            assert state["state"] == "in_flight"
            assert state["reads"] == 1
            assert not state["authorizes_payment"] and not state["authorizes_replay"]
        finally:
            writer.rollback()
    j.record(*TARGET, ticket, outcome="verified_result")
    assert j.inspect(*TARGET)["state"] == "verified_result"


def test_waiting_snapshot_cannot_grant_another_claim(setup):
    j, _, path, identity = setup
    other = api.StatusJournal(path, identity)
    observed = j.inspect(*TARGET)
    assert observed["state"] == "waiting" and observed["reads"] == 0
    other.claim(*TARGET, **POLICY)
    with pytest.raises(api.Hold):
        j.claim(*TARGET, **POLICY)
    assert j.inspect(*TARGET)["reads"] == 1


def test_open_snapshot_and_writer_share_no_uncommitted_data(setup):
    j, _, path, _ = setup
    with closing(sqlite3.connect(path)) as writer:
        assert writer.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
        with j._transaction(read_only=True) as snapshot:
            # The identity query already pinned the transaction's snapshot.
            ticket = j.claim(*TARGET, **POLICY)
            assert snapshot.execute("SELECT reads FROM lookups").fetchone()[0] == 0
    assert j.inspect(*TARGET)["reads"] == 1
    j.record(*TARGET, ticket, outcome="payment_required")
    assert j.inspect(*TARGET)["state"] == "payment_required"


def test_snapshot_connection_rejects_writes(setup):
    j, *_ = setup
    with j._transaction(read_only=True) as snapshot:
        with pytest.raises(sqlite3.OperationalError):
            snapshot.execute("UPDATE lookups SET reads=100")
    assert j.inspect(*TARGET)["reads"] == 0


def test_exclusive_lock_holds_without_creating_a_plan(setup, monkeypatch):
    j, _, path, _ = setup
    real_connect = sqlite3.connect

    def no_wait(*args, **kwargs):
        return real_connect(*args, timeout=0, **kwargs)

    monkeypatch.setattr(api.sqlite3, "connect", no_wait)
    with closing(real_connect(path)) as writer:
        writer.execute("BEGIN EXCLUSIVE")
        try:
            with pytest.raises(api.Hold):
                j.inspect(*TARGET)
            with pytest.raises(api.Hold):
                j.claim(*TARGET, **POLICY)
        finally:
            writer.rollback()
    assert j.inspect(*TARGET)["reads"] == 0


def test_snapshot_cannot_see_a_changed_uncommitted_identity(setup):
    j, _, path, identity = setup
    impostor = "1" * 64 if identity != "1" * 64 else "2" * 64
    with closing(sqlite3.connect(path)) as writer:
        writer.execute("BEGIN IMMEDIATE")
        writer.execute("UPDATE status_journal SET identity=?", (impostor,))
        assert j.inspect(*TARGET)["state"] == "waiting"
        with pytest.raises(api.Hold):
            api.StatusJournal(path, impostor).inspect(*TARGET)
        writer.commit()
    with pytest.raises(api.Hold):
        j.inspect(*TARGET)


def test_inspect_does_not_replace_unavailable_database(setup):
    _, _, path, identity = setup
    absent = path.with_name("nonexistent.sqlite")
    with pytest.raises(api.Hold):
        api.StatusJournal(absent, identity).inspect(*TARGET)
    assert not absent.exists()


def wait_plan(journal, stop_at=START + 12):
    decision = journal.wait_plan(*TARGET, stop_at=stop_at)
    assert decision["authorizes_read"] is False
    assert decision["authorizes_payment"] is False
    assert decision["authorizes_replay"] is False
    assert type(decision["cutoff"]) is int
    assert int(decision["observed_ns"]) >= int(decision["recorded_ns"])
    return decision


def test_spent_local_slot_is_never_reclaimed_on_cutoff(setup):
    j, clock, path, identity = setup
    restarted = api.StatusJournal(path, identity)
    token = j.claim(*TARGET, **POLICY)
    original = j.inspect(*TARGET)
    assert wait_plan(restarted)["decision"] == "wait_for_local_record"
    clock[0] = (START + 12) * SECOND
    assert wait_plan(restarted)["decision"] == "stop_unresolved"
    assert wait_plan(restarted)["reserved_reads"] == 1
    assert wait_plan(restarted)["review_at_ns"] is None
    assert j.inspect(*TARGET) == original
    with pytest.raises(api.Hold):
        restarted.claim(*TARGET, **POLICY)
    # A later response is useful evidence, even when this worker has stopped.
    clock[0] += SECOND
    j.record(*TARGET, token, outcome="verified_result")
    latest = wait_plan(restarted)
    assert latest["decision"] == "result_seen_after_cutoff"
    assert latest["local_state"] == "verified_result"
    assert int(latest["recorded_ns"]) == clock[0]
    assert wait_plan(j, START + 20)["decision"] == "result_seen"
    with pytest.raises(api.Hold):
        j.record(*TARGET, token, outcome="verified_result")


def test_old_result_read_at_cutoff_is_a_late_observation(setup):
    j, clock, *_ = setup
    j.record(*TARGET, j.claim(*TARGET, **POLICY), outcome="verified_result")
    before = wait_plan(j)
    assert before["decision"] == "result_seen"
    clock[0] = (START + 12) * SECOND
    late = wait_plan(j)
    assert late["decision"] == "result_seen_after_cutoff"
    assert before["recorded_ns"] == late["recorded_ns"]
    assert int(late["recorded_ns"]) < int(late["observed_ns"])


@pytest.mark.parametrize("offset", [-1, 0, 1])
@pytest.mark.parametrize("reserved", [False, True])
def test_neither_worker_nor_restarted_owner_extends_the_watch(setup, offset, reserved):
    j, clock, path, identity = setup
    if reserved:
        j.claim(*TARGET, **POLICY)
    clock[0] = (START + 60) * SECOND + offset
    snap = wait_plan(api.StatusJournal(path, identity), START + 99)
    expected = "wait_for_local_record" if reserved else "review_free_terms"
    assert snap["decision"] == (expected if offset < 0 else "stop_unresolved")
    assert snap["cutoff"] == START + 60
    assert int(snap["observed_ns"]) == clock[0]
    assert snap["reserved_reads"] == int(reserved)
    assert snap["review_at_ns"] is None
    assert j.inspect(*TARGET)["reads"] == int(reserved)


def test_review_only_when_full_retry_after_fits(setup):
    j, clock, *_ = setup
    token = j.claim(*TARGET, **POLICY)
    j.record(*TARGET, token, outcome="pending", retry_after_seconds=11)
    due = clock[0] + 11 * SECOND
    assert wait_plan(j, START + 11)["decision"] == "stop_unresolved"
    snap = wait_plan(j)
    assert snap["decision"] == "wait_to_review" and snap["review_at_ns"] == str(due)
    assert int(snap["review_at_ns"]) < snap["cutoff"] * SECOND
    clock[0] = due - 1
    assert wait_plan(j)["decision"] == "wait_to_review"
    clock[0] += 1
    assert wait_plan(j)["decision"] == "review_free_terms"
    assert j.inspect(*TARGET)["reads"] == 1
    with pytest.raises(api.Hold):
        j.claim(*TARGET, **{**POLICY, "verified_free_read": False})


def test_eligible_at_local_deadline_is_too_late(setup):
    j, clock, *_ = setup
    clock[0] = (START + 2) * SECOND
    j.record(*TARGET, j.claim(*TARGET, **POLICY), outcome="pending", retry_after_seconds=10)
    assert wait_plan(j)["decision"] == "stop_unresolved"
    assert wait_plan(j)["review_at_ns"] is None


@pytest.mark.parametrize("outcome", ["payment_required", "redirect", "conflict", "inconclusive", "failed"])
def test_terminal_evidence_stops_waiting_before_cutoff(setup, outcome):
    j, *_ = setup
    j.record(*TARGET, j.claim(*TARGET, **POLICY), outcome=outcome)
    d = wait_plan(j)
    assert d["decision"] == "stop_unresolved" and d["local_state"] == outcome
    assert d["review_at_ns"] is None


@pytest.mark.parametrize("bad", [None, 0, -1, 2**32, "12", True, 1.1, [], {}])
def test_cutoff_is_an_explicit_absolute_second(setup, bad):
    j, *_ = setup
    with pytest.raises(api.Hold):
        wait_plan(j, bad)
    assert j.inspect(*TARGET)["reads"] == 0


def test_clock_can_cross_cutoff_during_snapshot_or_reverse(setup, monkeypatch):
    j, _, path, identity = setup
    at = (START + 12) * SECOND
    when = iter([at - 1, at])
    monkeypatch.setattr(api, "_now", lambda: next(when))
    assert wait_plan(j)["decision"] == "stop_unresolved"
    when = iter([at, at - 1])
    with pytest.raises(api.Hold):
        wait_plan(api.StatusJournal(path, identity))


def test_new_waiter_requires_its_own_plan_and_identity(setup):
    j, _, path, identity = setup
    for target in ((b"other", TARGET[1]), (TARGET[0], b"other"), (b"", TARGET[1])):
        with pytest.raises(api.Hold):
            j.wait_plan(*target, stop_at=START + 60)
    wrong = ("a" if identity[0] != "a" else "b") + identity[1:]
    with pytest.raises(api.Hold):
        wait_plan(api.StatusJournal(path, wrong))
    with closing(sqlite3.connect(path)) as db:
        db.execute("UPDATE lookups SET state='unexpected'")
        db.commit()
    with pytest.raises(api.Hold):
        wait_plan(j)


def test_no_busy_wait_for_a_cutoff_check(setup, monkeypatch):
    j, _, path, _ = setup
    connect = sqlite3.connect
    seen = []

    def spy(*args, **kwargs):
        seen.append((args[0], kwargs.get("timeout")))
        return connect(*args, **kwargs)

    monkeypatch.setattr(api.sqlite3, "connect", spy)
    with closing(connect(path)) as other:
        other.execute("BEGIN EXCLUSIVE")
        with pytest.raises(api.Hold):
            wait_plan(j)
        other.rollback()
    assert seen == [(j._read_uri, 0)]
    assert j.inspect(*TARGET)["reads"] == 0


def test_pending_read_never_renews_a_stopped_watch(setup):
    j, clock, *_ = setup
    token = j.claim(*TARGET, **POLICY)
    clock[0] = (START + 60) * SECOND
    assert wait_plan(j)["decision"] == "stop_unresolved"
    j.record(*TARGET, token, outcome="pending", retry_after_seconds=0)
    assert wait_plan(j)["local_state"] == "deadline"
    assert wait_plan(j, START + 120)["decision"] == "stop_unresolved"
    with pytest.raises(api.Hold):
        j.claim(*TARGET, **POLICY)


def test_read_limit_cannot_extend_a_wait(setup):
    j, clock, *_ = setup
    for _ in range(3):
        j.record(*TARGET, j.claim(*TARGET, **POLICY), outcome="pending", retry_after_seconds=0)
        clock[0] += 5 * SECOND
    decision = wait_plan(j, START + 45)
    assert decision["decision"] == "stop_unresolved"
    assert decision["local_state"] == "limit_reached"
    assert decision["reserved_reads"] == decision["read_limit"] == 3


def test_waiters_have_independent_cutoffs_but_only_one_slot(setup):
    j, _, path, identity = setup
    token = j.claim(*TARGET, **POLICY)
    gate = Barrier(8)

    def worker(i):
        other = api.StatusJournal(path, identity)
        gate.wait(timeout=12)
        return wait_plan(other, START + (i % 2))

    with ThreadPoolExecutor(max_workers=8) as pool:
        observations = list(pool.map(worker, range(8)))
    assert [o["decision"] for o in observations] == ["stop_unresolved", "wait_for_local_record"] * 4
    assert {o["reserved_reads"] for o in observations} == {1}
    j.record(*TARGET, token, outcome="inconclusive")
    assert wait_plan(j)["decision"] == "stop_unresolved"


def test_wait_does_not_publish_uncommitted_result(setup):
    j, _, path, _ = setup
    j.claim(*TARGET, **POLICY)
    with closing(sqlite3.connect(path)) as writer:
        writer.execute("BEGIN IMMEDIATE")
        writer.execute("UPDATE lookups SET state='verified_result'")
        assert wait_plan(j)["decision"] == "wait_for_local_record"
        writer.rollback()
    assert wait_plan(j)["decision"] == "wait_for_local_record"
