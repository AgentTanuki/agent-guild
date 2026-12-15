"""Local UTC age comparison for buyer-owned rules. No network, wallet or clock reads.

Each invocation compares ONE field. A time in a listing is a claim. A maximum
over records can rule out coverage but cannot establish freshness of every row.
The result timestamp is a separate observation and need not equal either.
"""
from datetime import datetime
import json
import re
import sys

SOURCES = ("declared_coverage", "newest_evidence", "result_as_of")
UTC = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
                 r"(?:\.[0-9]{1,6})?(?:Z|\+00:00)")


def _time(text):
    if type(text) is not str or not UTC.fullmatch(text):
        raise ValueError("expected an explicit UTC time")
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def assess(*, source, as_of, reference_time, max_age_seconds):
    """Compare an untrusted date to a caller-supplied UTC time and inclusive limit.

    Invalid caller policy raises ValueError. Invalid evidence produces a hold.
    A buyer can skip old listings when current advertised coverage is required.
    Never use the source label or reference time from an untrusted candidate.
    """
    if type(source) is not str or source not in SOURCES:
        raise ValueError("choose a known timestamp role")
    if type(max_age_seconds) is not int or not 0 <= max_age_seconds < 2**53:
        raise ValueError("expected a non-negative safe integer in seconds")
    reference = _time(reference_time)
    age = None
    try:
        gap = reference - _time(as_of)
    except ValueError:
        status = "missing" if as_of is None else "invalid"
    else:
        age = (gap.days * 86_400 + gap.seconds) * 1_000_000 + gap.microseconds
        status = ("future" if age < 0 else
                  "too_old" if age > max_age_seconds * 1_000_000 else "within_limit")
    step = "hold"
    if status == "too_old" and source != "result_as_of":
        step = "skip_if_required"
    elif status == "within_limit":
        step = "check_other_requirements"
    return {
        "schema": "agent-guild/age-comparison/v1", "source": source, "comparison": status,
        "age_us": None if age is None else str(age), "max_age_seconds": max_age_seconds,
        "next": step, "timestamp_verified": False, "all_records_fresh": None,
        "task_accepted": None, "authorizes_payment": False, "authorizes_replay": False,
    }


def _parse(raw):
    def unique(entries):
        fields = dict(entries)
        if len(fields) != len(entries):
            raise ValueError("repeated field")
        return fields

    def invalid(_):
        raise ValueError("non-finite number")

    if type(raw) is not bytes or len(raw) > 1024:
        raise ValueError("provide one short comparison")
    parsed = json.loads(raw.decode("utf-8"), object_pairs_hook=unique, parse_constant=invalid)
    if type(parsed) is not dict or set(parsed) != {"source", "as_of", "reference_time", "max_age_seconds"}:
        raise ValueError("expected exactly four inputs")
    return assess(**parsed)


if __name__ == "__main__":
    try:
        if len(sys.argv) != 1:
            raise ValueError("stdin only")
        response = _parse(sys.stdin.buffer.read(1025))
    except (ValueError, RecursionError):
        print("Invalid age comparison. Hold.", file=sys.stderr)
        raise SystemExit(2)
    print(json.dumps(response, sort_keys=True))
