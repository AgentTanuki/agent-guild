"""Offline catalogue, no network, no production state, no paid operations."""
import json
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

from app.swarm import bazaar, scout

CAP = "handoff"


def service(identifier, matches=False):
    return {"resource": f"https://catalogue.example/{identifier}",
            "description": CAP if matches else "unrelated"}


class Catalogue:
    def __init__(self, total=458, *, matches=(), search=()):
        self.items = [service(i, i in matches) for i in range(1, total + 1)]
        self.search = [service(i) for i in search]
        self.requests = []
        self.errors = {}
        self.state = SimpleNamespace(swarm_state={})

    def fetch(self, url, **kwargs):
        assert kwargs == {"max_bytes": scout.MAX_REGISTRY_BYTES}
        path = urlsplit(url)
        if path.path.endswith("/search"):
            return {"resources": self.search}, "ok"
        assert path.path.endswith("/resources")
        q = parse_qs(path.query)
        start, width = (int(q[k][0]) for k in ("offset", "limit"))
        assert 20 <= width <= 300 and not width % 10 and not start % width
        self.requests.append((start, width))
        if len(self.requests) in self.errors:
            return self.errors[len(self.requests)]
        return ({"items": self.items[start:start + width],
                 "pagination": dict(total=len(self.items), limit=width, offset=start)}, "ok")

    def visit(self):
        mark = len(self.requests)
        candidates = scout.adapter_x402_bazaar(CAP, self.fetch, self.state)
        rows = [r["endpoint"].rsplit("/", 1)[1] for r in candidates]
        assert len(rows) == len(set(rows)) <= 5
        assert len(self.requests) - mark <= 2
        assert sum(n for _, n in self.requests[mark:]) <= 300
        # Simulate persisting the entire sweep and starting a new process.
        self.state = SimpleNamespace(swarm_state=json.loads(json.dumps(self.state.swarm_state)))
        assert not self.stats["snapshot_verified"]
        return rows

    @property
    def stats(self):
        return scout.bazaar_sweep_stats(self.state, CAP)


def test_one_failed_read_is_not_an_empty_catalogue():
    c = Catalogue(0)
    c.errors[1] = None, "http_503"
    assert c.visit() == []
    assert c.stats["scan_state"] == "fetch_failed"
    assert c.stats["pages_scanned"] == 0 and c.stats["last_complete_sweep_at"] is None
    assert c.visit() == []
    assert c.stats["scan_state"] == "empty" and c.stats["pages_scanned"] == 1


def test_mid_cycle_timeout_retries_exact_window_without_skipping_a_candidate():
    c = Catalogue(matches=[1, 150, 151, 278, 458])
    c.errors[2] = None, "timeout"
    assert c.visit() == ["1", "150"]
    assert c.stats["cursor"] == 150 and c.stats["scan_state"] == "fetch_failed"
    assert c.stats["pages_scanned"] == 1 and c.stats["last_complete_sweep_at"] is None
    assert c.visit() == ["151", "278"]
    assert c.requests[:3] == [(0, 150), (140, 140), (140, 140)]
    assert c.visit() == ["458"]
    assert c.stats["coverage"] == 1 and c.stats["scan_state"] == "end_offsets"
    assert c.stats["last_complete_sweep_at"]


@pytest.mark.parametrize("bad", [
    None, [], {}, {"items": []}, {"items": [], "pagination": []},
    {"items": [], "pagination": dict(limit=150, offset=0, total=458)},
    {"items": [None], "pagination": dict(limit=150, offset=0, total=1)},
    {"items": [dict(resourceInfo=1)], "pagination": dict(limit=150, offset=0, total=1)},
    {"items": [service(1)], "pagination": dict(limit=150, offset=1, total=2)},
    {"items": [service(1)], "pagination": dict(limit=150, offset=0, total=0)},
    {"items": [], "pagination": dict(limit=150, offset=0, total=True)},
    {"items": [], "pagination": dict(limit=150, offset=False, total=0)},
    {"items": [], "pagination": dict(limit=0, offset=0, total=0)},
    {"items": [], "pagination": dict(limit=99, offset=0, total=0)},
    {"items": [], "pagination": dict(limit=150, offset=0, total=2**60)},
    {"items": [], "pagination": dict(limit=150, offset=0, total=0), "partialResults": True},
])
def test_malformed_or_short_catalogue_holds_the_cursor_and_keeps_search_hits(bad):
    c = Catalogue(search=["ranking"])
    c.errors[1] = bad, "ok"
    assert c.visit() == ["ranking"]
    assert len(c.requests) == 1 and c.stats["pages_scanned"] == 0
    assert c.stats["scan_state"] == "invalid_page"
    assert c.stats["cursor"] == 0 and c.stats["last_complete_sweep_at"] is None


def test_five_per_call_preserves_the_ten_other_matches_in_the_same_page():
    c = Catalogue(15, matches=range(1, 16))
    rows = []
    for i in range(3):
        rows.extend(c.visit())
        assert c.stats["cursor"] == (5 * (i + 1)) % 15
    assert rows == list(map(str, range(1, 16)))
    assert c.stats["candidates_found"] == 15
    assert c.stats["last_complete_sweep_at"] and not c.stats["change_observed"]
    assert "catalogue.example" not in json.dumps(c.stats)


def test_twenty_repeating_search_hits_leave_room_for_catalogue():
    c = Catalogue(5, matches=range(1, 6), search=range(100, 120))
    for i in range(5):
        groups = [c.visit() for _ in range(4)]
        assert [item for rows in groups for item in rows] == list(map(str, range(100, 120)))
        assert len(c.requests) == i and c.stats["scan_state"] == "ranked_only"
        assert c.visit()[-1] == str(i + 1)
    assert len(c.requests) == 5


def test_failed_catalogue_keeps_all_five_search_places():
    c = Catalogue(5, search=range(100, 120))
    c.errors[1] = None, "http_429"
    for _ in range(4):
        c.visit()
    assert c.requests == []
    assert c.visit() == list(map(str, range(100, 105)))
    assert c.stats["scan_state"] == "fetch_failed"


def test_switch_at_first_boundary_reveals_message_hidden_by_naive_paging():
    c = Catalogue()
    pool = c.items.copy()
    pool.insert(150, service("X", True))
    # Both views contain X. It moves into the slice already read.
    before = [r for r in pool if r != service(402)]
    after = [r for r in pool if r != service(42)]
    assert before[150] == after[149] == service("X", True)
    assert before[:150] + after[150:] == c.items
    c.errors[1] = (dict(items=before[:150], pagination=dict(offset=0, limit=150, total=458)), "ok")
    c.items = after
    assert c.visit() == ["X"]
    assert c.stats["change_observed"]
    assert c.visit() == []
    assert c.stats["scan_state"] == "end_changed"
    assert c.stats["last_complete_sweep_at"] is None


def test_even_matching_overlaps_cannot_prove_absence():
    c = Catalogue()
    original = list(c.items)
    # X moves from 402 to 42 without disturbing the overlap at 141..150.
    c.items[41] = service("X", True)
    original[401] = service("X", True)
    c.errors[1] = (dict(items=original[:150], pagination=dict(offset=0, limit=150, total=458)), "ok")
    assert not c.visit() and not c.visit()
    assert c.stats["scan_state"] == "end_offsets"
    assert c.stats["coverage_basis"] == "offsets_only"
    assert not c.stats["snapshot_verified"]


def test_changed_total_prevents_clean_end_even_if_overlap_is_equal():
    c = Catalogue()
    assert c.visit() == []
    c.items.append(service("late", True))
    assert c.visit() == ["late"]
    assert c.stats["scan_state"] == "end_changed"
    assert c.stats["last_complete_sweep_at"] is None


def test_shrink_past_cursor_does_not_invent_a_complete_pass():
    c = Catalogue()
    c.visit()
    c.items = [service("one", True)]
    assert c.visit() == []
    assert c.stats["cursor"] == 0 and c.stats["scan_state"] == "catalogue_shrank"
    assert c.stats["last_complete_sweep_at"] is None
    assert c.visit() == ["one"]
    assert c.stats["scan_state"] == "end_offsets"


def test_oversized_page_uses_a_smaller_aligned_retry_next_cycle():
    c = Catalogue(matches=[151])
    c.errors[2] = None, "oversized_response"
    assert c.visit() == []
    assert c.stats["cursor"] == 150 and c.stats["max_page"] < 140
    assert c.visit() == ["151"]
    assert c.requests[2] == (140, 70)


def test_legacy_completion_marker_does_not_carry_forward():
    c = Catalogue()
    c.state.swarm_state = {"scout": {"bazaar_sweeps": {CAP: {
        "cursor": 10000, "coverage": 1, "last_complete_sweep_at": "untrusted"}}}}
    c.visit()
    assert c.requests[0] == (0, 150)
    assert not c.stats["last_complete_sweep_at"]


def test_large_catalogue_can_reach_every_boundary_on_restart():
    # Fixed synthetic size and endpoints, no live registry dependency.
    n = 52539
    targets = {1, 150, 151, 280, 281, 300, 900, 25200, 50400, n}
    c = Catalogue(n, matches=targets)
    seen = []
    for _ in range(300):
        seen.extend(c.visit())
        if c.stats["last_complete_sweep_at"]:
            break
    assert len(c.requests) <= 526 and c.stats["last_complete_sweep_at"]
    assert not c.stats["change_observed"]
    assert seen == list(map(str, sorted(targets)))
    assert all(a < b < a + width for (a, width), (b, _) in zip(c.requests, c.requests[1:]))


def test_runner_passes_its_store_and_reports_incomplete_reads(monkeypatch):
    c = Catalogue()
    c.state.demand_feed_entries = lambda: [dict(capability=CAP, genuine_lookups=1)]
    c.errors[1] = None, "http_503"
    from app.swarm import runner
    monkeypatch.setattr(runner, "pending_demand", lambda store: {})
    monkeypatch.setattr(scout, "_persist", lambda store: None)
    summary = scout.run_scout(c.state, c.fetch, adapters={"bazaar": scout.adapter_x402_bazaar})
    report = summary["adapters"]["bazaar"]
    assert report["status"] == "partial" and report["ok"] is False
    assert report["catalogue"][0]["state"] == "fetch_failed"
    assert c.stats["scan_state"] == "fetch_failed"


@pytest.mark.parametrize(("n", "stride"), [
    (1, 1), (5, 1), (6, 1), (19, 1), (20, 1), (21, 2), (39, 2), (40, 2),
    (41, 3), (51, 7), (60, 3), (100, 1), (148, 5), (149, 1), (150, 1),
    (151, 2), (278, 3), (279, 7), (280, 5), (281, 2), (300, 10), (301, 29),
    (459, 1), (459, 2), (512, 97), (2051, 107), (3200, 31), (10311, 997),
])
def test_fresh_and_dense_pages_preserve_every_matching_row_across_restarts(n, stride):
    targets = list(range(1, n + 1, stride))
    c = Catalogue(n, matches=targets)
    found = []
    for _ in range(n + 1):
        found.extend(c.visit())
        if c.stats["last_complete_sweep_at"]:
            break
    assert found == list(map(str, targets))
    assert c.stats["last_complete_sweep_at"] and not c.stats["change_observed"]


def test_capacity_immediately_before_and_after_boundary():
    c = Catalogue(350, matches=[10, 20, 30, 40, 150, 151, 152, 153, 154, 155, 156, 350])
    assert c.visit() == ["10", "20", "30", "40", "150"]
    assert c.stats["cursor"] == 150
    assert c.visit() == ["151", "152", "153", "154", "155"]
    assert c.stats["cursor"] == 155
    assert c.visit() == ["156"]
    assert c.stats["cursor"] == 300
    assert c.visit() == ["350"]
    assert c.stats["last_complete_sweep_at"]


def test_unexpected_discovery_body_uses_catalogue_without_echoing_bad_fields():
    c = Catalogue(2, matches=[1])
    fetch = c.fetch
    def bad_search(url, **kwargs):
        if "/search?" in url:
            return {"resources": {"error": "not a resource list"}}, "ok"
        return fetch(url, **kwargs)
    c.fetch = bad_search
    assert c.visit() == ["1"]
    assert not c.stats["search_ok"]
    assert "resource list" not in json.dumps(c.stats)


def test_changed_page_during_a_partial_read_is_rechecked():
    c = Catalogue(12, matches=range(1, 13))
    assert c.visit() == list("12345")
    c.items[1] = service("new", True)
    assert "new" in c.visit()
    assert c.stats["change_observed"]
    assert c.visit() == ["6", "7", "8", "9", "10"]
    assert c.visit() == ["11", "12"]
    assert c.stats["scan_state"] == "end_changed"


def test_search_and_catalogue_dedupe_by_resource_within_one_call():
    c = Catalogue(10, matches=range(1, 11), search=[1, 2, 3, 4, 5, 5])
    assert c.visit() == ["1", "2", "3", "4", "5"]
    assert c.requests == []
    assert c.visit() == ["1", "2", "3", "4", "5"]
    assert c.stats["cursor"] == 5
    c.visit()
    assert c.visit() == ["1", "2", "3", "4", "6"]


def test_last_good_walk_distinguished_from_current_failure():
    c = Catalogue(10)
    c.visit()
    old = c.stats["last_complete_sweep_at"]
    c.errors[2] = None, "deadline"
    c.visit()
    assert c.stats["scan_state"] == "fetch_failed"
    assert c.stats["coverage"] == 0
    assert old and old == c.stats["last_complete_sweep_at"]


def test_large_response_does_not_bypass_read_limits():
    c = Catalogue(1800, matches=[151, 281, 521, 720, 880, 1800])
    hits = c.visit()
    c.errors[3] = None, "oversized_response"
    assert c.visit() == []
    assert c.stats["cursor"] == 280
    assert c.stats["max_page"] < 270
    for _ in range(30):
        hits.extend(c.visit())
        if c.stats["scan_state"] in ("end_changed", "end_offsets"):
            break
    assert {"151", "281", "521", "720", "880", "1800"}.issubset(hits)
    assert c.stats["scan_state"] == "end_changed"

@pytest.mark.parametrize(("key", "field", "value", "accept"), [
    ("test", "description", "Latest prices for each asset", False),
    ("test", "description", "Backtest inputs", False),
    ("test", "serviceName", "x402-payment-test", True),
    ("test", "name", "Contest", False),
    ("test", "description", "testπ", False),
    ("test", "description", "A test. Next field", True),
    ("test", "title", "Test Results", True),
    ("test", "resource", "https://service.example/latest?name=test", False),
    ("test", "resource", "https://test.example/status", False),
    ("test", "resource", "https://service.example/v1/test/run", True),
    ("github", "resource", "https://service.example/repo#github", False),
    ("github", "iconUrl", "https://github.com/icons", False),
    ("github", "tags", ["GitHub"], False),
    ("github", "accepts", [{"extra": {"example": "GitHub"}}], False),
    ("github", "extensions", {"example": "GitHub"}, False),
    ("github", "description", {"body": "GitHub"}, False),
    ("github", "description", "Check GitHub issues", True),
    ("github", "description", "GitHubber", False),
    ("fact-check", "description", "Fact check a claim", True),
    ("fact-check", "description", "Perform a FACT_CHECK", True),
    ("fact-check", "description", "fact-checker rankings", False),
    ("fact-check", "resource", "https://service.example/api/fact-check", True),
    ("c++", "name", "C++ templates", True),
    ("c++", "name", "C templates", False),
    ("", "name", "anything", False),
])
def test_literal_match_is_scoped_to_visible_operation_text(key, field, value, accept):
    item = {"resource": "https://service.example/", field: value}
    assert bazaar.advertises(item, key) is accept


def test_ranked_hits_still_get_a_place_when_their_words_differ():
    c = Catalogue(3, search=["relay"])
    c.items[1]["tags"] = [CAP]
    c.items[2]["description"] = "worker handoff"
    assert c.visit() == ["relay", "3"]

@pytest.mark.parametrize("ranking_size", [5, 6, 7, 8, 9, 10, 12, 14, 15, 16, 19, 20])
def test_ranked_positions_then_one_catalogue_read(ranking_size):
    ranked = list(range(100, 100 + ranking_size))
    c = Catalogue(2, matches=[1, 2], search=ranked)
    first = []
    for _ in range(ranking_size // 5):
        first.extend(c.visit())
        assert not c.requests
    first.extend(c.visit())
    assert len(c.requests) == 1
    assert set(map(str, ranked)).issubset(first)
    assert "1" in first
    assert c.visit() == ["100", "101", "102", "103", "104"]


def test_shorter_new_ranking_does_not_strand_catalogue_cursor():
    c = Catalogue(2, matches=[1, 2], search=range(100, 120))
    c.visit()
    c.visit()
    c.search = [service(k) for k in range(200, 206)]
    assert c.visit() == ["200", "201", "202", "203", "1"]
    assert c.visit() == ["200", "201", "202", "203", "204"]
    assert c.visit() == ["205", "200", "201", "202", "2"]
