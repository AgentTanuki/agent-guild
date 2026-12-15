"""Status polling stays on the original order, with one read at a time."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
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
