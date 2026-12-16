"""Cursor bookkeeping for Coinbase Bazaar discovery. No network or wallet use.

Offsets are positions in a changing result set. Visiting every position is
never evidence that a resource or a prior payment was absent. In particular,
`last_complete_sweep_at` is only the end of an offset pass with no detected
change. The service does not give us a snapshot identifier.
"""
from __future__ import annotations

from hashlib import sha256
import json
from typing import Any

# At most 300 catalogue rows per cycle. CDP rounds limits to multiples of
# ten and rounds offsets down to a multiple of that limit. A smaller page
# can overlap the previous one without going back to its beginning.
PAGE_SIZE = 150
MIN_SIZE = 20
PAGE_BUDGET = 2
VERSION = 2


def new_state() -> dict[str, Any]:
    return dict(version=VERSION, cursor=0, offset=0, limit=PAGE_SIZE, prefix=None,
                pages_scanned=0, catalogue_total=0, candidates_found=0,
                last_complete_sweep_at=None, coverage=0.0, scan_state="ready",
                coverage_basis="offsets_only", snapshot_verified=False,
                change_observed=False, max_page=PAGE_SIZE, search_cursor=0)


def endpoint(item: Any) -> str:
    if not isinstance(item, dict):
        return ""
    value = item.get("resource")
    info = item.get("resourceInfo")
    if not value and isinstance(info, dict):
        value = info.get("url")
    return value if isinstance(value, str) and value.strip() else ""


def digest(items: list) -> str:
    # Hash ordered resource identities only. A server can update quality
    # counters without changing the order. Never persist a raw page.
    ids = [endpoint(item) for item in items]
    return sha256(json.dumps(ids, separators=(",", ":")).encode()).hexdigest()


def next_window(start: int, cursor: int, maximum: int) -> tuple[int, int]:
    """Furthest aligned end that covers at least one previously seen row."""
    windows = []
    for size in range(MIN_SIZE, maximum + 1, 10):
        offset = cursor // size * size
        if start <= offset < cursor:
            windows.append((offset + size, offset, size))
    if windows:
        _, offset, size = max(windows)
        return offset, size
    # Some boundaries have no overlap within the previous window. The
    # preceding full page's width always divides this cursor.
    return cursor, max(n for n in range(MIN_SIZE, maximum + 1, 10) if cursor % n == 0)


def failed(state: dict, reason: str) -> None:
    """Leave the next unread position intact on a failed request."""
    state["scan_state"] = "fetch_failed"
    if reason in ("oversized_response", "oversized_or_malformed_chunked"):
        # A smaller request resumes next cycle, never in a tight retry loop.
        if state["limit"] > MIN_SIZE:
            size = max(MIN_SIZE, state["limit"] // 20 * 10)
            cursor = state["cursor"]
            state.update(max_page=size, limit=size, offset=cursor // size * size,
                         prefix=None, change_observed=bool(cursor))


def inspect(state: dict, doc: Any) -> tuple[list, int, int] | None:
    """Validate one envelope. Return rows, first unchecked local index, total."""
    state["scan_state"] = "invalid_page"
    if not isinstance(doc, dict):
        return None
    page = doc.get("pagination")
    rows = doc.get("items", doc.get("resources"))
    if not isinstance(page, dict) or not isinstance(rows, list):
        return None
    offset, size, total = (page.get(k) for k in ("offset", "limit", "total"))
    if (any(type(v) is not int for v in (offset, size, total))
            or offset != state["offset"] or not MIN_SIZE <= size <= state["limit"]
            or size % 10 or offset % size
            or not 0 <= total < 2**53 or doc.get("partialResults", False) is not False
            or len(rows) != min(size, max(0, total - offset))
            or any(not endpoint(row) for row in rows)):
        return None

    cursor = state["cursor"]
    if size < state["limit"]:
        # A documented smaller aligned page is usable. Never jump by the
        # originally requested width when the server applied a lower cap.
        if cursor - offset >= size:
            return None
        state.update(max_page=min(state["max_page"], size), limit=size)
    if cursor and cursor >= total:
        # A shrinking catalogue can strand a checkpoint at or past its new
        # end. This is an interrupted pass. Start again on the next cycle.
        state.update(cursor=0, offset=0, limit=state["max_page"], prefix=None,
                     catalogue_total=total, coverage=0.0, change_observed=True,
                     scan_state="catalogue_shrank")
        return None
    skip = cursor - offset
    if not 0 <= skip <= len(rows):
        return None
    if cursor == 0:
        state["change_observed"] = False
    elif total != state["catalogue_total"]:
        state["change_observed"] = True
    if skip and digest(rows[:skip]) != state["prefix"]:
        # The approved action here is only to consider public candidates.
        # Re-inspect the changed overlap. Nothing about this is a receipt.
        state["change_observed"] = True
        skip = 0
    return rows, skip, total


def advance(state: dict, rows: list, used: int, total: int, now: str) -> bool:
    """Commit only positions actually examined. True means stop this cycle."""
    start = state["offset"]
    cursor = start + used
    state.update(pages_scanned=state["pages_scanned"] + 1, catalogue_total=total,
                 coverage=round(cursor / total, 6) if total else 0.0)
    if cursor == total:
        if state["change_observed"]:
            state["scan_state"] = "end_changed"
        else:
            state["scan_state"] = "end_offsets" if total else "empty"
            state["last_complete_sweep_at"] = now
        state.update(cursor=0, offset=0, limit=state["max_page"], prefix=None)
        return True
    if used < len(rows):
        # Output is full midway through this page. Re-read this exact
        # aligned window on the next pass and compare the examined prefix.
        offset, size = start, state["limit"]
    else:
        offset, size = next_window(start, cursor, state["max_page"])
    state.update(cursor=cursor, offset=offset, limit=size,
                 prefix=digest(rows[offset-start:used]) if offset < cursor else None,
                 scan_state="in_progress")
    return False
