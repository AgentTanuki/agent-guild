"""Which previously recorded bytes are missing? Offline only, with no retry authority."""
from __future__ import annotations

import hashlib
import json
import re
from typing import NamedTuple

SCHEMA = "agent-guild/byte-map/1"
MAX_BYTES = 64 * 1024 * 1024
MAX_PIECES = 1024
MAX_MAP = 128 * 1024
_DIGEST = re.compile("[0-9a-f]{64}")


class Saved(NamedTuple):
    """One local fragment in the original byte representation, with a zero-based offset."""
    scope: str
    start: int
    body: bytes


class Partial(NamedTuple):
    """A separately observed HTTP single range. Supply identity bytes before text decoding."""
    scope: str
    start: int
    body: bytes
    status: int
    requested: str
    content_range: str
    content_encoding: str | None = None


def _require(test):
    if not test:
        raise ValueError("invalid byte evidence")


def _hash(raw):
    return hashlib.sha256(raw).hexdigest()


def _digest(value):
    return type(value) is str and len(value) == 64 and _DIGEST.fullmatch(value) is not None


def _serialize(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def context(order: bytes, source: bytes) -> str:
    """Bind an opaque order reference (include issuer and revision) and exact source reference."""
    for value in (order, source):
        _require(type(value) is bytes and 1 <= len(value) <= 8192)
    return _hash(_serialize([SCHEMA, _hash(order), _hash(source)]))


def _layout(size, pairs):
    _require(type(size) is int and 1 <= size <= MAX_BYTES)
    _require(type(pairs) is list and 1 <= len(pairs) <= MAX_PIECES)
    last = -1
    for pair in pairs:
        _require(type(pair) is tuple and len(pair) == 2)
        lo, hi = pair
        _require(type(lo) is int and type(hi) is int and last < lo <= hi < size)
        last = hi


def remember(scope: str, data: bytes, spans: list[tuple[int, int]], *, mode: str) -> tuple[bytes, str]:
    """After validating a full copy, record inclusive ranges and a digest to store separately.

    The caller authenticates the initial data, scope and ranges. The returned hash needs
    an independent trusted store before a handoff. The map does not prove origin.
    """
    _require(_digest(scope) and type(data) is bytes and type(mode) is str and mode in ("local", "http"))
    _layout(len(data), spans)
    rows = [[a, b, _hash(data[a:b + 1])] for a, b in spans]
    raw = _serialize(dict(schema=SCHEMA, scope=scope, mode=mode, size=len(data),
                          whole=_hash(data), spans=rows))
    _require(len(raw) <= MAX_MAP)
    return raw, _hash(raw)


def _parse(raw):
    _require(type(raw) is bytes and 0 < len(raw) <= MAX_MAP)
    d = json.loads(raw.decode("ascii"))
    _require(type(d) is dict and set(d) == {"schema", "scope", "mode", "size", "whole", "spans"})
    _require(d["schema"] == SCHEMA and d["mode"] in ("local", "http"))
    _require(_digest(d["scope"]) and _digest(d["whole"]))
    rows = d["spans"]
    _require(type(rows) is list and 1 <= len(rows) <= MAX_PIECES)
    _require(all(type(r) is list and len(r) == 3 and _digest(r[2]) for r in rows))
    _layout(d["size"], [(a, b) for a, b, _ in rows])
    _require(raw == _serialize(d))
    return d


def _check_piece(r, d, by_start):
    expected = Saved if d["mode"] == "local" else Partial
    _require(type(r) is expected and len(r) == len(expected._fields))
    _require(_digest(r.scope) and r.scope == d["scope"])
    _require(type(r.start) is int and r.start in by_start and type(r.body) is bytes)
    end, _ = by_start[r.start]
    if type(r) is Partial:
        # A conservative subset of single-range replies. The HTTP caller checks
        # for redirects, duplicate headers, multipart bodies and any decoding.
        _require(type(r.status) is int and r.status == 206)
        _require(type(r.requested) is str and r.requested == f"bytes={r.start}-{end}")
        _require(type(r.content_range) is str and
                 r.content_range == f"bytes {r.start}-{end}/{d['size']}")
        _require(r.content_encoding is None or
                 (type(r.content_encoding) is str and r.content_encoding == "identity"))


def review(pin: str, raw: bytes, pieces: list[Saved | Partial]) -> dict:
    """Compare evidence, leaving the purchase on hold even on a complete match.

    No body, URL, credentials or untrusted labels are returned. An observed absence
    means only that a fragment wasn't supplied here. No source is contacted.
    """
    base = dict(decision="hold", authorized_actions=[], origin_proven=False,
                payment_authorized=False, retry_authorized=False,
                whole_copy_matches=False, selected_bytes_match=False)
    if not _digest(pin) or type(raw) is not bytes or not 0 < len(raw) <= MAX_MAP or _hash(raw) != pin:
        return dict(base, reason="unbound_map")
    try:
        d = _parse(raw)
    except (ValueError, TypeError, OverflowError, RecursionError):
        return dict(base, reason="invalid_map")
    by_start = {a: (b, h) for a, b, h in d["spans"]}
    try:
        _require(type(pieces) is list and len(pieces) <= 2 * MAX_PIECES)
        total = 0
        for r in pieces:
            _check_piece(r, d, by_start)
            total += len(r.body)
            _require(total <= 2 * MAX_BYTES)
    except ValueError:
        return dict(base, reason="invalid_observation")

    found, repeated, changed = {}, set(), set()
    for r in pieces:
        end, expected = by_start[r.start]
        if r.start in found:
            repeated.add(r.start)
        found[r.start] = r.body
        if len(r.body) != end - r.start + 1 or _hash(r.body) != expected:
            changed.add(r.start)

    gaps = [[a, b] for a, (b, _) in by_start.items() if a not in found]
    selected = sum(b - a + 1 for a, (b, _) in by_start.items())
    base.update(source_bytes=d["size"], selected_bytes=selected,
                missing_ranges=gaps, absent_bytes=sum(b - a + 1 for a, b in gaps),
                repeated_starts=sorted(repeated), changed_starts=sorted(changed))
    if repeated or changed:
        return dict(base, reason="conflicting_evidence")
    if gaps:
        return dict(base, reason="missing_bytes")
    # HTTP ranges are checked independently. This module never combines HTTP
    # responses or infers an entire object from matching extracts.
    if d["mode"] == "local" and selected == d["size"]:
        digest = hashlib.sha256()
        for start in by_start:
            digest.update(found[start])
        if digest.hexdigest() != d["whole"]:
            return dict(base, reason="inconsistent_whole")
        return dict(base, reason="whole_matches", selected_bytes_match=True, whole_copy_matches=True)
    return dict(base, reason="ranges_match", selected_bytes_match=True)
