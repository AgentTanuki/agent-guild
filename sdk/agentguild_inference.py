"""Read-only review of overlapping OpenAI batches. Python 3.10+, standard library.

One private workflow, one stable custom_id per logical item across all attempts.
Use authenticated, terminal observations plus a complete send journal. See
verifiers/inference/README.md. This module never submits a request.
"""
from collections import defaultdict
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
import json
import math
import re


class Hold(ValueError):
    """Treat the entire review as inconclusive. Never fall back to resending."""


@dataclass(frozen=True)
class Sent:
    """Persist separately. A lost batch ID or missing send record stops review."""

    batch_id: str
    input_file_id: str
    input_sha256: str


@dataclass(frozen=True)
class File:
    file_id: str
    data: bytes


@dataclass(frozen=True)
class Capture:
    batch: bytes                      # terminal Batch JSON
    original: File
    output: File | None
    errors: File | None


@dataclass(frozen=True)
class Finding:
    custom_id: str
    state: str
    results: int
    expired: int
    unresolved: int

    @property
    def authorizes_payment(self):
        return False


def _need(ok):
    if not ok:
        raise Hold("incomplete or conflicting batch evidence")


def _label(value):
    _need(type(value) is str and re.fullmatch(r"[!-~]{1,256}", value))
    return value


def _obj(pairs):
    result = dict(pairs)
    _need(len(result) == len(pairs))
    return result


def _number(s):
    x = float(s)
    _need(math.isfinite(x))
    return x


def _decode(raw):
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_obj,
                           parse_float=_number, parse_constant=_number)
        _need(type(value) is dict)
        return value
    except (ValueError, RecursionError, OverflowError):
        raise Hold("malformed evidence") from None


def _lines(file):
    if file is None:
        return
    for raw in BytesIO(file.data):
        line = raw.removesuffix(b"\n")
        _need(0 < len(line) <= 4 * 1024**2)
        item = _decode(line)
        yield _label(item.get("custom_id")), item, line


def _digest(data):
    return sha256(data).hexdigest()


def _index(scope, sent, captures):
    _need(type(scope) is bytes and len(scope) == 32)
    _need(type(sent) is tuple and type(captures) is tuple)
    _need(0 < len(sent) == len(captures) <= 64)
    by_id = {}
    for entry in sent:
        _need(type(entry) is Sent and _label(entry.batch_id) not in by_id)
        _need(_label(entry.input_file_id) and type(entry.input_sha256) is str)
        _need(re.fullmatch("[0-9a-f]{64}", entry.input_sha256))
        by_id[entry.batch_id] = entry
    components = []
    total_bytes = 0
    files = {}
    for cap in captures:
        _need(type(cap) is Capture and type(cap.batch) is bytes and len(cap.batch) <= 1024**2)
        obj = _decode(cap.batch)
        bid = _label(obj.get("id"))
        _need(bid in by_id and obj.get("object") == "batch")
        entry = by_id.pop(bid)
        _need(obj.get("status") in ("completed", "cancelled", "expired"))
        _need(obj.get("input_file_id") == entry.input_file_id)
        _need(type(cap.original) is File)
        parts = [bid, _digest(cap.batch)]
        for key, file in (("input_file_id", cap.original), ("output_file_id", cap.output),
                          ("error_file_id", cap.errors)):
            _need(key in obj)
            if file is None:
                _need(obj[key] is None)
                parts.append(None)
                continue
            _need(type(file) is File and type(file.data) is bytes)
            total_bytes += len(file.data)
            _need(total_bytes <= 64 * 1024**2)
            fid = _label(file.file_id)
            _need(obj[key] == fid)
            digest = _digest(file.data)
            if key == "input_file_id":
                _need(digest == entry.input_sha256)
            if fid in files:
                # Reusing exactly one input file is legal. Result files must be distinct.
                _need(key == "input_file_id" and files[fid] == (key, digest))
            files[fid] = key, digest
            parts.append([fid, digest])
        components.append(parts)
    return _digest(b"AG-inference-v1\0" + scope + json.dumps(sorted(components)).encode())


def seal(scope, sent, captures):
    """At trusted capture, pin file identities and exact bytes outside the bundle.

    The digest is local continuity evidence only. It cannot establish provenance,
    exclude another attempt, or replace authenticated reads.
    """
    return _index(scope, sent, captures)


def _attempt(cap, requests, observed):
    batch = _decode(cap.batch)
    inputs = set()
    for key, item, line in _lines(cap.original):
        _need(key not in inputs and len(inputs) < 50000)
        _need(item.get("method") == "POST" and type(item.get("body")) is dict)
        _need(_label(item.get("url")) == batch.get("endpoint"))
        digest = _digest(line)
        _need(requests.setdefault(key, digest) == digest)
        _need(len(requests) <= 100000)
        inputs.add(key)
    _need(inputs)
    used = set()
    success = failures = 0
    for file, is_error in ((cap.output, False), (cap.errors, True)):
        for key, item, _ in _lines(file):
            _need(key in inputs and key not in used)
            used.add(key)
            _need("response" in item and "error" in item)
            response, error = item["response"], item["error"]
            state = "unresolved"
            if response is None:
                _need(is_error and type(error) is dict)
                if error.get("code") == "batch_expired":
                    _need(batch["status"] == "expired")
                    state = "expired"
            else:
                _need(type(response) is dict and error is None)
                status = response.get("status_code")
                _need(type(status) is int and 100 <= status <= 599)
                if 200 <= status < 300:
                    _need(not is_error)
                    state = "result"
                    success += 1
                else:
                    _need(is_error)
                    failures += 1
            observed[key].append(state)
    for key in inputs - used:
        observed[key].append("unresolved")
    counts = batch.get("request_counts")
    _need(type(counts) is dict and all(type(counts.get(k)) is int and counts[k] >= 0
                                       for k in ("total", "completed", "failed")))
    _need(counts["total"] == len(inputs) and counts["completed"] >= success)
    _need(counts["completed"] <= success + len(inputs - used))
    _need(counts["failed"] >= failures)
    _need(counts["completed"] + counts["failed"] <= counts["total"])


def review(scope, sent, captures, *, pinned):
    """Return advisory findings in local custom_id order. Never emits a retry file."""
    _need(type(pinned) is str and pinned == _index(scope, sent, captures))
    requests = {}
    observed = defaultdict(list)
    for cap in captures:
        _attempt(cap, requests, observed)
    out = []
    for key, states in sorted(observed.items()):
        ok, late, unknown = (states.count(x) for x in ("result", "expired", "unresolved"))
        if ok > 1:
            action = "compare_results"
        elif unknown:
            action = "resolve_attempts"
        elif ok:
            action = "result_seen"
        else:
            action = "review_expiry"
        out.append(Finding(key, action, ok, late, unknown))
    return tuple(out)
