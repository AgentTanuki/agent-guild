"""Name a purchase before a seller or a replacement worker creates a request.

One authorized sample per (principal, task, requirement, sample number).
Pure comparison, no signing, journal writes or HTTP. Use the returned tuple
with PurchaseJournal and a currently authorized, independently checked issuer.
"""
from dataclasses import dataclass
from hashlib import sha256
import json
import re

from .agentguild_purchase import Hold


def _need(ok, why):
    if not ok:
        raise Hold(why)


def _id(value):
    _need(type(value) is str and re.fullmatch("[0-9a-f]{64}", value), "digest")
    return bytes.fromhex(value)


def _hash(value):
    _need(type(value) is bytes and 0 < len(value) <= 1048576, "original bytes")
    return sha256(value).hexdigest()


def _time(t):
    return type(t) is int and 0 < t <= 253402300799


def _amount(value):
    _need(type(value) is str and re.fullmatch("[1-9][0-9]{0,17}", value), "atomic amount")
    return int(value)


@dataclass(frozen=True)
class Slot:
    requirement: str
    sample: int
    request_sha256: str
    terms_sha256: str
    atomic: str
    valid_until: int

    def key(self):
        _need(type(self.sample) is int and 0 <= self.sample < 128, "sample number")
        return _id(self.requirement) + bytes([self.sample])

    def fields(self):
        self.key()
        _id(self.request_sha256)
        _id(self.terms_sha256)
        _amount(self.atomic)
        _need(_time(self.valid_until), "expiry")
        return [self.requirement, self.sample, self.request_sha256, self.terms_sha256,
                self.atomic, self.valid_until]


@dataclass(frozen=True)
class Allocation:
    principal: str
    task: str
    journal: str
    maximum_atomic: str
    slots: tuple[Slot, ...]

    def digest(self):
        _id(self.principal)
        _id(self.task)
        _id(self.journal)
        _need(type(self.slots) is tuple and 1 <= len(self.slots) <= 128 and
              all(type(s) is Slot for s in self.slots), "slots")
        records = sorted(s.fields() for s in self.slots)
        _need(len({s.key() for s in self.slots}) == len(self.slots), "duplicate sample")
        _need(sum(_amount(s.atomic) for s in self.slots) <= _amount(self.maximum_atomic),
              "plan exceeds limit")
        data = ["ag/fixed-base-usdc/1", self.principal, self.task, self.journal,
                self.maximum_atomic, records]
        return sha256(json.dumps(data, separators=(",", ":")).encode("ascii")).hexdigest()


def bind(plan, *, trusted_digest, journal_id, requirement, sample, request, terms, atomic,
         now, uncertainty, finish_by):
    """Produce (intent, request, terms) only for the approved exact-price Base USDC offer.

    All comparison inputs must be obtained independently. The caller checks
    the original signed allocation, amount extracted from exact terms, active
    authority and remaining overall balance. A hard future completion bound is
    needed. Recheck at use. No fallback to a new live quote or an estimated time.
    """
    _need(type(plan) is Allocation and _id(plan.digest()) == _id(trusted_digest), "changed plan")
    _need(_id(journal_id) == _id(plan.journal), "different journal")
    _id(requirement)
    _need(type(sample) is int and 0 <= sample < 128, "sample number")
    selected = next((s for s in plan.slots if (s.requirement, s.sample) == (requirement, sample)), None)
    _need(selected is not None, "no allocation")
    _need(_amount(atomic) == _amount(selected.atomic), "price changed")
    _need(_hash(request) == selected.request_sha256 and _hash(terms) == selected.terms_sha256,
          "changed request or terms")
    _need(_time(now) and _time(finish_by) and type(uncertainty) is int and uncertainty >= 0 and
          now <= finish_by and finish_by + uncertainty < selected.valid_until, "outside quote lifetime")
    # Changing the quote, task budget, journal identity or workstation cannot
    # create a new key. Changing the backing journal can still lose history.
    intent = b"ag/purchase-slot/1\0" + _id(plan.principal) + _id(plan.task) + selected.key()
    return intent, request, terms
