"""Local preflight for one Tereno-style work proposal. Standard library only.

The buyer must preserve its own evidence requirements and allowed capability.
A proposal cannot supply or relax these expectations. This code never runs an
action, follows a URL, places an order or treats an estimate as a final quote.
"""
from dataclasses import dataclass
from decimal import Decimal
import json
import re


@dataclass(frozen=True)
class Need:
    address: str
    subject_kind: str
    evidence_type: str
    capability: str
    max_micro_usdc: int


@dataclass(frozen=True)
class Review:
    reasons: tuple[str, ...]

    @property
    def next_step(self):
        return "hold" if self.reasons else "verify_terms_locally"

    @property
    def authorizes_payment(self):
        return False


def _check(ok):
    if not ok:
        raise ValueError("unsupported proposal")


def _unique(pairs):
    values = dict(pairs)
    _check(len(values) == len(pairs))
    return values


def _invalid(_):
    raise ValueError("nonfinite number")


def _identifier(s):
    _check(type(s) is str and re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", s))
    return s


def _price(value):
    # Convert without rounding. Preserve sub-micro and over-precision errors.
    _check(type(value) in (Decimal, int))
    number = Decimal(value)
    _check(number.is_finite() and not number.is_signed() and number.adjusted() <= 11)
    digits = number.as_tuple()
    _check(-6 <= digits.exponent <= 11 and len(digits.digits) <= 18)
    integer = int("".join(map(str, digits.digits)))
    return integer * 10 ** (digits.exponent + 6)


def _review(need, raw):
    _check(type(need) is Need and type(need.max_micro_usdc) is int)
    _check(0 <= need.max_micro_usdc < 10**18)
    _check(type(need.address) is str and re.fullmatch("0x[0-9a-fA-F]{40}", need.address))
    _check(int(need.address, 16) and need.subject_kind in ("evm_contract", "evm_token"))
    evidence, capability = _identifier(need.evidence_type), _identifier(need.capability)
    _check(type(raw) is bytes and 0 < len(raw) <= 256 * 1024)
    obj = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique,
                     parse_float=Decimal, parse_constant=_invalid)
    _check(type(obj) is dict and obj["schemaVersion"] == "1.0.0")
    canonical, pricing = obj["canonicalObjective"], obj["pricing"]
    _check(type(canonical) is dict and type(pricing) is dict and type(canonical["subject"]) is dict)
    _check(type(obj["unresolvedRequirements"]) is list)
    subject = canonical["subject"]
    reasons = []
    if (subject.get("network") != "eip155:8453" or subject.get("kind") != need.subject_kind or
            type(subject.get("id")) is not str or subject["id"].lower() != need.address.lower()):
        reasons.append("subject_mismatch")
    if canonical.get("requestedEvidenceTypes") != [evidence]:
        reasons.append("evidence_mismatch")
    if obj.get("supportedCapabilities") != [capability]:
        reasons.append("capability_mismatch")
    if obj.get("resolutionState") not in ("AVAILABLE", "GENERATABLE"):
        reasons.append("coverage_incomplete")
    if obj["unresolvedRequirements"]:
        reasons.append("requirements_unresolved")
    if pricing.get("kind") != "estimate" or pricing.get("currency") != "USDC":
        reasons.append("unknown_pricing")
    if _price(pricing["selectedTotalPriceUsd"]) > need.max_micro_usdc:
        reasons.append("over_local_limit")
    if pricing.get("withinMaxBudget") is not True:
        reasons.append("budget_unconfirmed")
    return Review(tuple(reasons))


def review(need, raw):
    """Compare the returned plan to ONE locally allowed Base tool and evidence type.

    A pass only permits further review. Validate the seller, exact order, price,
    scope, policy, expiry and any existing paid attempts separately. No remote
    content is interpreted as an instruction, including proposed next actions.
    """
    try:
        return _review(need, raw)
    except (ValueError, TypeError, OverflowError, KeyError, RecursionError, ArithmeticError):
        return Review(("unsupported_shape",))
