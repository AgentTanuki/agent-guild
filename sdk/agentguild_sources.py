"""Local comparison of two receipts for the same ordered public sources.

Never fetch a URL, follow a path inside a receipt, or execute captured material.
Caller pins come from outside the supplied files. Even exact equality proves
neither independence, origin, timeliness, custody nor a right to payment.
"""
from datetime import datetime, timezone
from hashlib import sha256
import json
import re

SCHEMA = "agent-guild/source-observations/v1"
_LIMIT = 8_000_000
_GIT = re.compile("[0-9a-f]{40}")
_HEX = re.compile("[0-9a-f]{64}")
_FILE = re.compile("[A-Za-z0-9._-]{1,180}")
_MODES = ("body", "gist", "git_tree")
_FIELDS = {"started", "ended", "url", "http", "bytes", "sha256", "complete",
           "content_type", "content_encoding", "date", "etag", "status_detail"}


def _need(ok, why):
    if not ok:
        raise ValueError(why)


def _exact(value, fields):
    _need(type(value) is dict and value.keys() == set(fields), "wrong receipt fields")


def _unique(items):
    result = {}
    for k, v in items:
        _need(k not in result, "repeated field")
        result[k] = v
    return result


def _text(value, limit):
    return (type(value) is str and 0 < len(value) <= limit and value.isascii()
            and all(32 <= ord(c) < 127 for c in value))


def _uri(value):
    # Opaque labels. This check cannot establish that a destination is safe.
    return _text(value, 2048) and value.startswith("https://") and not any(
        c in value for c in (" ", "#", "@", "\\")) and len(value) > 8


def _instant(s):
    _need(_text(s, 30) and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{6})?Z", s),
          "expected UTC timestamp")
    return datetime.fromisoformat(s[:-1]).replace(tzinfo=timezone.utc)


def _digest(value):
    return type(value) is str and _HEX.fullmatch(value) is not None


def _size(value):
    return type(value) is int and 0 <= value <= 2**53 - 1


def root(value):
    """SHA-256 of compact, ASCII, sorted-key JSON. Lists stay in input order."""
    encoded = json.dumps(value, ensure_ascii=True, sort_keys=True, allow_nan=False,
                         separators=(",", ":")).encode("ascii")
    return sha256(encoded).hexdigest()


def _reading(item):
    _exact(item, _FIELDS)
    begin, end = _instant(item["started"]), _instant(item["ended"])
    code = item["http"]
    _need(end >= begin and _uri(item["url"]), "invalid read context")
    _need(code is None or type(code) is int and 100 <= code <= 599, "HTTP status")
    _need(_size(item["bytes"]) and _digest(item["sha256"]), "body digest")
    for field in ("content_type", "content_encoding", "date", "etag", "status_detail"):
        _need(item[field] is None or _text(item[field], 512), "response metadata")
    _need(type(item["complete"]) is bool, "completion")
    return end, (item["complete"] and code == 200 and item["status_detail"] is None
                 and item["content_encoding"] in (None, "identity"))


def _files(files):
    _need(type(files) is list and len(files) <= 10_000, "file list")
    last = ""
    for item in files:
        _exact(item, ("name", "bytes", "sha256"))
        name = item["name"]
        _need(_text(name, 180) and _FILE.fullmatch(name) and name not in (".", "..")
              and name > last, "file names must be distinct, flat and sorted")
        _need(_size(item["bytes"]) and _digest(item["sha256"]), "file issue")
        last = name
    return root(files) if files else None


def _load(raw, digest, targets):
    _need(type(raw) is bytes and 0 < len(raw) <= _LIMIT and _digest(digest)
          and sha256(raw).hexdigest() == digest, "receipt digest")
    try:
        doc = json.loads(raw.decode("ascii"), object_pairs_hook=_unique)
    except (RecursionError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("unreadable JSON") from exc
    _exact(doc, ("schema", "observer", "purpose", "deadline", "request_policy",
                 "targets", "sources", "targets_sha256", "payloads_sha256"))
    _need(doc["schema"] == SCHEMA and _text(doc["observer"], 128), "schema or observer")
    _need(doc["purpose"] in ("retrospective", "prospective"), "purpose")
    _need(doc["request_policy"] == "public GET, identity encoding, no credentials or redirects",
          "read policy")
    if doc["deadline"] is not None:
        _instant(doc["deadline"])
    items = doc["targets"]
    _need(type(items) is list and 0 < len(items) <= 250 and all(_uri(t) for t in items)
          and len(set(items)) == len(items), "target list")
    _need(_digest(targets) and root(items) == doc["targets_sha256"] == targets, "changed target list")
    _need(type(doc["sources"]) is list and len(doc["sources"]) == len(items), "missing source")
    roots = []
    for i, row in enumerate(doc["sources"], 1):
        _exact(row, ("ordinal", "source", "mode", "revision", "state", "reads",
                     "files", "payload_sha256"))
        _need(type(row["ordinal"]) is int and row["ordinal"] == i and row["source"] == items[i-1],
              "wrong source ordering")
        _need(row["mode"] in _MODES and row["state"] in ("observed", "unreadable"), "state")
        revision = row["revision"]
        _need(revision is None or _text(revision, 40) and _GIT.fullmatch(revision), "revision")
        reads = row["reads"]
        _need(type(reads) is list and 1 <= len(reads) <= 10_002, "missing readings")
        checked = [_reading(r) for r in reads]
        _need(len({r["url"] for r in reads}) == len(reads), "duplicate reading")
        value = _files(row["files"])
        _need(value == row["payload_sha256"], "payload digest")
        if row["state"] == "unreadable":
            _need(value is None, "unreadable source with files")
        else:
            _need(value is not None and all(ok for _, ok in checked), "incomplete result")
            if row["mode"] == "body":
                _need(revision is None and len(reads) == 1 and reads[0]["url"] == row["source"]
                      and row["files"] == [dict(name="body", bytes=reads[0]["bytes"],
                                                 sha256=reads[0]["sha256"])], "body mismatch")
            elif row["mode"] == "gist":
                _need(revision is not None and len(reads) == 1, "gist evidence")
            else:
                _need(revision is not None and len(reads) == len(row["files"]) + 2, "tree evidence")
                for r, file in zip(reads[2:], row["files"]):
                    _need((r["bytes"], r["sha256"]) == (file["bytes"], file["sha256"]),
                          "tree body differs")
        roots.append([row["source"], value])
    _need(root(roots) == doc["payloads_sha256"], "batch payload digest")
    return doc


def _late(doc):
    deadline = doc["deadline"]
    last = max(_instant(r["ended"]) for s in doc["sources"] for r in s["reads"])
    return None if deadline is None else last > _instant(deadline)


def inspect(raw, *, digest, targets):
    """Check the two caller pins, structure, coverage and self-reported cutoff."""
    doc = _load(raw, digest, targets)
    return dict(sources=len(doc["sources"]),
                observed=sum(s["state"] == "observed" for s in doc["sources"]),
                files=sum(len(s["files"]) for s in doc["sources"]),
                payloads_sha256=doc["payloads_sha256"], purpose=doc["purpose"],
                past_reported_deadline=_late(doc),
                independent_origin_proven=False, authorizes_payment=False)


def match_file(raw, content, *, digest, targets, ordinal, name):
    """Compare bytes already held locally. No path or URL access."""
    doc = _load(raw, digest, targets)
    _need(type(ordinal) is int and 1 <= ordinal <= len(doc["sources"])
          and type(name) is str and type(content) is bytes, "file selector")
    row = doc["sources"][ordinal-1]
    return dict(name=name, bytes=len(content), sha256=sha256(content).hexdigest()) in row["files"]


def compare(first, second, *, first_digest, second_digest, targets):
    """Compare at file and response layers, without deciding which reading is true."""
    a = _load(first, first_digest, targets)
    b = _load(second, second_digest, targets)
    out = []
    for left, right in zip(a["sources"], b["sources"]):
        def responses(row):
            return [(r["url"], r["http"], r["complete"], r["bytes"], r["sha256"]) for r in row["reads"]]
        if left["mode"] != right["mode"] or "unreadable" in (left["state"], right["state"]):
            outcome = "unresolved"
        elif left["payload_sha256"] != right["payload_sha256"]:
            outcome = "file_set_or_bytes_differ"
        elif left["revision"] != right["revision"]:
            outcome = "same_files_revision_differs"
        elif responses(left) != responses(right):
            outcome = "same_files_response_differs"
        else:
            outcome = "same_files_and_bodies"
        out.append(dict(ordinal=left["ordinal"], outcome=outcome))
    return dict(comparisons=out, same_observer_label=a["observer"] == b["observer"],
                first_past_deadline=_late(a), second_past_deadline=_late(b),
                same_declared_deadline=a["deadline"] == b["deadline"],
                same_receipt=first_digest == second_digest, independent_origin_proven=False,
                authorizes_payment=False)
