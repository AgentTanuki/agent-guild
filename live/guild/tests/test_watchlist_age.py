"""Unpaid evidence screening before a machine decides whether to request a quote."""
from datetime import datetime, timedelta, timezone
import json
from typing import get_args

import pytest

from app import main, mcp_server, watchlist, x402
from tests.test_mcp_x402 import _call
from tests.test_watchlist_evidence import buyer, ring
from tests.test_watchlist_local import ROOT, encoded, local, safety


NOW = datetime(2026, 12, 14, 12, tzinfo=timezone.utc)
WINDOWS = ("1d", "7d", "30d", "90d")
COUNTS = ("within_age_limit", "older_than_limit", "undated", "invalid_date", "future")
PATH = "/flags/preview"


def age(*dates, window="7d"):
    ctx = [{"latest_included_at": t} for t in dates]
    result = watchlist._age_counts(ctx, window, NOW)
    assert sum(result[k] for k in COUNTS) == result["subjects"] == len(dates)
    safety(result)
    return result


@pytest.mark.parametrize("w", WINDOWS)
def test_exact_age_boundary_and_microseconds(w):
    end = NOW
    first = end - timedelta(days=int(w[:-1]))
    dates = [first.isoformat(), end.isoformat().replace("+00:00", "Z")]
    inside = age(*dates, window=w)
    assert inside["all_subjects_recent"] is True and inside["within_age_limit"] == 2
    assert inside["max_age_seconds"] == int(w[:-1]) * 86400
    almost = timedelta(microseconds=1)
    dates.extend([(first-almost).isoformat(), (end+almost).isoformat(), None, "bad date"])
    mixed = age(*dates, window=w)
    assert mixed == age(*reversed(dates), window=w)
    assert mixed["all_subjects_recent"] is False and [mixed[k] for k in COUNTS] == [2, 1, 1, 1, 1]
    assert mixed["checked_at"] == NOW.isoformat() and mixed["window"] == w


@pytest.mark.parametrize("value", [
    "", "2026-12-14", "2026-12-14T12:00:00", "2026-12-14T12:00:00-00:00",
    "2026-02-30T12:00:00Z", "2026-12-14T12:00:00.0000001Z", "2026-12-14T12:00:00Z\n",
    "2026-12-14T11:00:00+01:00", 0, True, [], {},
])
def test_invalid_evidence_cannot_establish_freshness(value):
    result = age(NOW.isoformat(), value)
    assert result["invalid_date"] == 1 and result["all_subjects_recent"] is None


def test_empty_unknown_or_future_cannot_give_positive_signal():
    for d in ([], [None], [NOW.isoformat(), (NOW+timedelta(seconds=1)).isoformat()]):
        assert age(*d)["all_subjects_recent"] is None


def test_same_bytes_as_signed_local_example(buyer, monkeypatch):
    client, _, _ = buyer
    sample = json.loads((ROOT / "verifiers/watchlist/local-example.json").read_bytes())
    pack = sample["export"]
    material = {k: v for k, v in pack["document"].items() if k not in
                {"version", "issued_at", "expires_at", "issuer"}}
    pins = sample["pins"]
    clock = datetime.fromisoformat(sample["clock"])
    monkeypatch.setattr(watchlist, "_material", lambda store: material)
    monkeypatch.setattr(watchlist, "_now", lambda: clock)
    for w in WINDOWS:
        q = client.get(PATH, params={"evidence_window": w}).json()
        assert q["watchlist_id"] == pins["watchlist_id"] and q["version"] == pins["version"]
        report = q["evidence_age"]
        verified = local.verify_signed(encoded(pack), expected_watchlist_id=pins["watchlist_id"],
                expected_version=pins["version"], expected_issuer=pins["issuer"], now=clock,
                max_age_seconds=report["max_age_seconds"])
        assert verified["issuer_authenticated"] and verified["in_validity_window"]
        assert {k: report[k] for k in verified["evidence"]} == verified["evidence"]
        assert (verified["state"] == "signed_match") == (w != "1d")
        assert report["within_age_limit"] == (1 if w == "1d" else 2)
        assert watchlist._version(material) == pins["version"]


def test_free_http_mcp_and_manifest_agree(buyer, monkeypatch):
    client, db, fac = buyer
    monkeypatch.setattr(mcp_server, "store", db)
    guide = client.get("/.well-known/agent-guild.json").json()["watchlist_age_check"]
    assert guide == watchlist.age_guide()
    assert tuple(guide["windows"]) == WINDOWS == get_args(watchlist.EvidenceWindow)
    assert guide["cost_credits"] == 0 and not guide["authorizes_payment"] and not guide["authorizes_replay"]
    assert guide["method"] == "GET" and guide["mcp"] == "guild_watchlist_preview"
    empty = client.get(guide["path"]).json()
    assert empty["evidence_age"]["subjects"] == 0
    assert not empty["version"] and empty["evidence_age"]["all_subjects_recent"] is None
    private = ring(db)
    clock = datetime.now(timezone.utc)
    monkeypatch.setattr(watchlist, "_now", lambda: clock)

    def never(*args, **kwargs):
        raise AssertionError("free checks must never issue, charge or settle")

    monkeypatch.setattr(watchlist, "issue", never)
    monkeypatch.setattr(x402, "_facilitator", never)
    monkeypatch.setattr(main, "meter", never)
    before = client.get(PATH).json()
    assert "evidence_age" not in before and before == _call(guide["mcp"], {}).structured_content
    for w in WINDOWS:
        args = {"evidence_window": w}
        res = client.get(PATH, params=args)
        assert res.status_code == 200 and res.headers["Cache-Control"] == "no-store"
        assert "PAYMENT-REQUIRED" not in res.headers
        current = res.json()
        if w == "7d":
            assert current == client.get(guide["path"]).json() and args == guide["arguments"]
        assert current == _call(guide["mcp"], args).structured_content
        assert all(p["id"] not in res.text for p in private)
        facts = current.pop("evidence_age")
        assert facts["all_subjects_recent"] is True and facts["within_age_limit"] == 2
        assert facts["window"] == w and current == before
        safety(facts)
    assert not fac.settle_calls
    # The evidence ages without a graph change. A new clock cannot change the saleable version.
    monkeypatch.setattr(watchlist, "_now", lambda: clock + timedelta(days=10))
    later = client.get(guide["path"]).json()
    assert later.pop("evidence_age")["older_than_limit"] == 2 and later == before
    for profile in private:
        db.agents[profile["id"]]["first_party"] = True
    first_party = client.get(PATH, params={"evidence_window": "90d"}).json()
    assert first_party["evidence_age"]["all_subjects_recent"] is True
    assert first_party["availability"] == "insufficient_evidence" and first_party["version"] is None
    assert not first_party["evidence_url"]


@pytest.mark.parametrize("bad", ["", "24h", "7", "0d", "-1d", "07d", "7D", "7d ", "42d", "1.0d"])
def test_bad_limit_is_never_silently_ignored(buyer, monkeypatch, bad):
    client, _, fac = buyer
    def never(*args, **kwargs):
        raise AssertionError("invalid input reached watchlist storage")
    monkeypatch.setattr(watchlist, "_material", never)
    assert client.get(PATH, params={"evidence_window": bad}).status_code == 422
    assert _call("guild_watchlist_preview", {"evidence_window": bad}).is_error
    assert not fac.settle_calls


def test_duplicate_limit_fails_without_choosing_one(buyer):
    client, _, _ = buyer
    assert client.get(PATH + "?evidence_window=7d&evidence_window=1d").status_code == 422
    with pytest.raises(ValueError):
        age(window="8d")
