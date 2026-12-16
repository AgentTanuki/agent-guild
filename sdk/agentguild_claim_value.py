"""Local USDC prize accounting for a Solana worker. Python 3.10+, no I/O.

Use the worker's own authenticated claim records and policy. Inputs are strict
JSON bytes. This arithmetic check does not verify issuers, RPCs, signatures,
claim rights, prices, identity, or account ownership. Never authorizes signing.
"""
import hashlib
import json
import re

PROFILE = "solana-mainnet-usdc-claim/1"
GENESIS = "5eykt4UsFv8P8NJdTREpY1vzqKqZKvdpKuc147dw2N9d"
MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
MAX = 2**64 - 1
NO = dict(authorizes_payment=False, authorizes_signature=False, proves_earnings=False)
AMOUNTS = ("gross_usdc", "deduct_usdc", "retained_usdc", "top_up_lamports",
           "receipt_lamports", "token_account_lamports", "network_fee_lamports")
BALANCES = ("escrow_usdc", "worker_usdc", "payer_usdc", "worker_lamports",
            "receipt_lamports", "token_account_lamports", "payer_lamports")
POLICY = ("min_retained_usdc", "max_deduct_usdc", "min_free_lamports",
          "max_deposit_lamports", "max_worker_fee_lamports")


class _Stop(ValueError):
    pass


def _check(condition, code="invalid"):
    if not condition:
        raise _Stop(code)


def _unique(pairs):
    row = dict(pairs)
    _check(len(row) == len(pairs), "duplicate_field")
    return row


def _bad_number(_):
    raise _Stop("number_must_be_a_string")


def _parse(blob):
    _check(type(blob) is bytes and 1 <= len(blob) <= 16_384, "size")
    return json.loads(blob.decode("utf-8"), object_pairs_hook=_unique,
                      parse_float=_bad_number, parse_int=_bad_number, parse_constant=_bad_number)


def _exact(row, keys):
    _check(type(row) is dict and row.keys() == set(keys), "fields")
    return row


def _u(s):
    _check(type(s) is str and re.fullmatch(r"0|[1-9][0-9]{0,19}", s) and int(s) <= MAX, "base_units")
    return int(s)


def _digest(s):
    _check(type(s) is str and re.fullmatch("[a-f0-9]{64}", s) and s != "0"*64, "digest")
    return s


def _numbers(row, names):
    return {name: _u(row[name]) for name in names}


def _pin(terms):
    # A commitment to the exact economic terms and a separately pinned local claim.
    raw = json.dumps(terms, separators=(",", ":"), sort_keys=True).encode("ascii")
    return hashlib.sha256(b"agentguild/claim-terms/1\0" + raw).hexdigest()


def _terms(row, expected):
    _exact(row, (*AMOUNTS, "profile", "claim", "genesis", "mint", "fee_payer"))
    _check(row["profile"] == PROFILE and row["genesis"] == GENESIS and
           row["mint"] == MINT, "wrong_asset_or_network")
    _exact(expected, ("claim", "gross_usdc"))
    _check(_digest(row["claim"]) == _digest(expected["claim"]), "wrong_claim")
    values = _numbers(row, AMOUNTS)
    gross, deduct, retained, top, receipt, token, fee = (values[k] for k in AMOUNTS)
    _check(gross == _u(expected["gross_usdc"]), "wrong_award")
    _check(gross > 0 and retained > 0 and retained + deduct == gross, "usdc_breakdown")
    _check(0 < receipt <= MAX - token and fee > 0, "native_breakdown")
    mode = row["fee_payer"]
    _check((mode == "worker" and deduct == top == 0) or
           (mode == "provider" and deduct > 0 and top > 0), "unsupported_flow")
    _check(top <= MAX - fee if top else receipt + token <= MAX - fee, "overflow")
    own_fee = fee if mode == "worker" else 0
    deposits = receipt + token
    delta = top - deposits - own_fee
    return dict(gross_usdc=str(gross), retained_usdc=str(retained),
                deduct_usdc=str(deduct), worker_fee_lamports=str(own_fee),
                top_up_lamports=str(top), deposited_lamports=str(deposits),
                free_delta_lamports=str(delta), terms_sha256=_pin(row))


def _safe(fn):
    def checked(*args, **kwargs):
        try:
            return {**fn(*args, **kwargs), **NO}
        except _Stop as exc:
            return dict(state="hold", reason=str(exc), **NO)
        except (KeyError, ValueError, TypeError, UnicodeError, OverflowError, RecursionError):
            return dict(state="hold", reason="invalid", **NO)
    checked.__name__ = fn.__name__
    checked.__doc__ = fn.__doc__
    return checked


@_safe
def preview(quote, policy, *, expected, free_lamports, now, max_age):
    """Project one fresh offer against local limits. UTC seconds, no fee conversion."""
    row = _exact(_parse(quote), ("terms", "observed", "expires"))
    p = _numbers(_exact(_parse(policy), POLICY), POLICY)
    _check(type(now) is int and type(max_age) is int and 0 < now <= MAX and
           0 < max_age <= 3600, "clock")
    seen, expiry = _u(row["observed"]), _u(row["expires"])
    _check(0 < seen <= now < min(expiry, seen + max_age), "refresh")
    view = _terms(row["terms"], expected)
    before = _u(free_lamports)
    _check(before + int(view["top_up_lamports"]) <= MAX, "overflow")
    left = before + int(view["free_delta_lamports"])
    limits = [
        ("below_usdc_floor", int(view["retained_usdc"]) < p["min_retained_usdc"]),
        ("deduction_limit", int(view["deduct_usdc"]) > p["max_deduct_usdc"]),
        ("fee_limit", int(view["worker_fee_lamports"]) > p["max_worker_fee_lamports"]),
        ("deposit_limit", int(view["deposited_lamports"]) > p["max_deposit_lamports"]),
        ("native_shortfall", left < p["min_free_lamports"]),
    ]
    alerts = [k for k, failed in limits if failed]
    return dict(state="hold" if alerts else "within_reported_limits", reasons=alerts,
                projected_free_lamports=str(left), recheck_before=str(min(seen+max_age, expiry)), **view)


def _observation(row, expected):
    _exact(row, ("terms", "receipt", "before", "after"))
    value = _terms(row["terms"], expected)
    identity = _digest(row["receipt"])
    a, b = [_numbers(_exact(row[k], BALANCES), BALANCES) for k in ("before", "after")]
    top, deduct = int(value["top_up_lamports"]), int(value["deduct_usdc"])
    _check(a["worker_lamports"] + top <= MAX, "overflow")
    if not top:
        _check(not any(v[k] for v in (a, b) for k in ("payer_usdc", "payer_lamports")),
               "unexpected_payer")
    _check(a["receipt_lamports"] == 0 and
           (a["token_account_lamports"] == 0) == (int(row["terms"]["token_account_lamports"]) > 0),
           "account_state")
    _check(a["token_account_lamports"] or a["worker_usdc"] == 0, "new_account")
    changes = {"escrow_usdc": -int(value["gross_usdc"]), "worker_usdc": int(value["retained_usdc"]),
               "payer_usdc": deduct, "worker_lamports": int(value["free_delta_lamports"]),
               "receipt_lamports": int(row["terms"]["receipt_lamports"]),
               "token_account_lamports": int(row["terms"]["token_account_lamports"]),
               "payer_lamports": -top-int(row["terms"]["network_fee_lamports"]) if top else 0}
    _check(all(b[k]-a[k] == changes[k] for k in BALANCES), "balance_mismatch")
    return identity, value


@_safe
def reconcile(left, right, *, expected, prior_terms=None):
    """Compare two separately verified projections of the same finalized claim."""
    first, second = _parse(left), _parse(right)
    identity, result = _observation(first, expected)
    _observation(second, expected)
    _check(first == second, "views_disagree")
    if prior_terms is not None:
        _check(_digest(prior_terms) == result["terms_sha256"], "changed_terms")
    return dict(state="observed", terms_compared=prior_terms is not None,
                receipt=identity, **result)


@_safe
def batch(records):
    """All-or-hold over 1–32 separate full claims. No persistent deduplication."""
    _check(type(records) is list and 1 <= len(records) <= 32, "batch_size")
    totals = dict.fromkeys(("gross_usdc", "retained_usdc", "deduct_usdc",
                            "deposited_lamports", "top_up_lamports", "worker_fee_lamports",
                            "free_delta_lamports"), 0)
    claims, receipts = set(), set()
    compared = 0
    for record in records:
        _exact(record, ("left", "right", "expected", "prior_terms"))
        v = reconcile(**record)
        _check(v["state"] == "observed", v.get("reason", "unresolved"))
        _check(record["expected"]["claim"] not in claims, "duplicate_claim")
        _check(v["receipt"] not in receipts, "duplicate_receipt")
        claims.add(record["expected"]["claim"])
        receipts.add(v["receipt"])
        compared += v["terms_compared"]
        for k in totals:
            totals[k] += int(v[k])
    return dict(state="observed", full_claims=len(records), prior_terms_compared=compared,
                totals={k: str(v) for k, v in totals.items()})
