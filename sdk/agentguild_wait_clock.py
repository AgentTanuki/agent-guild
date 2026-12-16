"""Attach one named clock to one wait for an existing StatusJournal result.

Standard library only. No signatures, writes, requests, payments or retries.
Pin the plan before use. A trusted scheduler must authenticate the observer,
provide a conservative clock bound and retain the original decision. A local
digest detects changes relative to that pin. It does not authenticate a peer.
"""
from dataclasses import dataclass
from hashlib import sha256
import json
import re

from .agentguild_status import Hold, StatusJournal

NS = 1_000_000_000
MAX = 2**62 - 1
SCHEMA = "ag/local-wait/1"


def _require(condition):
    if not condition:
        raise Hold("missing or inconsistent local wait evidence")


def _name(value):
    _require(type(value) is str and re.fullmatch("[a-f0-9]{64}", value))
    return value


def _id(value):
    _require(type(value) is bytes and 0 < len(value) <= 4096)
    return sha256(value).hexdigest()


def _number(value, least=1, greatest=MAX):
    _require(type(value) is int and least <= value <= greatest)
    return value


def _decimal(value, least=1):
    _require(type(value) is str and re.fullmatch("0|[1-9][0-9]{0,18}", value))
    return _number(int(value), least)


def _json(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")


@dataclass(frozen=True)
class Wait:
    """Private labels are SHA-256 digests. The two limits are exact UTC seconds."""
    wait: str
    observer: str
    clock: str
    journal: str
    intent: str
    lookup: str
    stop_at: int
    order_deadline: int

    def pin(self):
        labels = [self.wait, self.observer, self.clock, self.journal, self.intent, self.lookup]
        values = [SCHEMA, *map(_name, labels), _number(self.stop_at, 1, 2**32-1),
                  _number(self.order_deadline, 1, 2**32-1)]
        return sha256(_json(values)).hexdigest()

    def _header(self, pin):
        _require(self.pin() == _name(pin))
        return dict(schema=SCHEMA, plan=pin, wait=self.wait, observer=self.observer,
                    clock=self.clock, cutoff=min(self.stop_at, self.order_deadline))

    def observe(self, journal, intent, lookup, *, pin, observer, clock, max_error_ns):
        """Read once using the named local host UTC clock. Save returned bytes privately.

        The bound must cover the actual post-read timestamp, including any skew,
        resolution or steps. Use None if that guarantee is unavailable. The clock
        name is a binding supplied by the caller, never a remote clock selector.
        """
        head = self._header(pin)
        _require(type(journal) is StatusJournal and journal.identity == self.journal
                 and (_id(intent), _id(lookup)) == (self.intent, self.lookup)
                 and _name(observer) == self.observer and _name(clock) == self.clock)
        error = None if max_error_ns is None else str(_number(max_error_ns, 0))
        # Ask for the shared limit so a changed original deadline is detectable
        # even if the observer's private cutoff was already earlier.
        row = journal.wait_plan(intent, lookup, stop_at=2**32-1)
        _require(row["cutoff"] == self.order_deadline)
        _require(row["local_state"] == "verified_result" and row["reserved_reads"] > 0)
        recorded = _decimal(row["recorded_ns"])
        seen = _decimal(row["observed_ns"])
        _require(recorded <= seen)
        return _json(dict(**head, observed_ns=str(seen), local_write_ns=str(recorded),
                          max_error_ns=error, local_state="verified_result"))

    def assess(self, copies, *, pin, sighting_pin):
        """Compare retained copies of ONE sighting. Never pick the fastest clock.

        Separate waits or later sightings are separate assessments. Only supply
        authenticated copies from the named observer. Obtain sighting_pin from
        the retained original, never from an untrusted copy. At the cutoff, preserve
        an unresolved wait even if a later result is independently verified.
        """
        def answer(reason, **fields):
            return dict(timing=reason, in_time=reason == "before_cutoff",
                        authorized_actions=[], **fields)

        try:
            head = self._header(pin)
            _require(type(copies) in (list, tuple) and len(copies) <= 64)
            if not copies:
                return answer("no_observation")
            _require(all(type(c) is bytes and 0 < len(c) <= 1024 for c in copies))
            if len(set(copies)) != 1:
                return answer("conflicting_copies")
            raw = copies[0]
            _require(sha256(raw).hexdigest() == _name(sighting_pin))
            doc = json.loads(raw.decode("ascii"))
            _require(type(doc) is dict)
            observed = _decimal(doc["observed_ns"])
            written = _decimal(doc["local_write_ns"])
            error = doc["max_error_ns"]
            expected = dict(**head, local_state="verified_result", observed_ns=str(observed),
                            local_write_ns=str(written), max_error_ns=error)
            _require(written <= observed and raw == _json(expected))
            evidence = dict(wait=self.wait, observer=self.observer, clock=self.clock,
                            cutoff=head["cutoff"], observation_sha256=sha256(raw).hexdigest())
            if error is None:
                return answer("unknown_clock_error", **evidence)
            radius = _decimal(error, 0)
            first, last = observed - radius, observed + radius
            cutoff = head["cutoff"] * NS
            if last < cutoff:
                outcome = "before_cutoff"
            elif first >= cutoff:
                outcome = "at_or_after_cutoff"
            else:
                outcome = "overlaps_cutoff"
            return answer(outcome, earliest_ns=str(first), latest_ns=str(last), **evidence)
        except (Hold, KeyError, TypeError, ValueError, RecursionError, OverflowError):
            return answer("invalid_evidence")
