"""Synthetic example only. No remote calls or wallet details."""
from pathlib import Path
import hashlib
import json
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sdk"))
import agentguild_claim_value as tool


def encode(data):
    return json.dumps(data, separators=(",", ":")).encode()


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def policy():
    return dict(min_retained_usdc="310000", max_deduct_usdc="150000", min_free_lamports="100000",
                max_deposit_lamports="1400000", max_worker_fee_lamports="30000")


def sample(sponsor=True, *, name="synthetic", gross=None, deduct=None):
    # Numbers are illustrative. Never reuse these limits or dates as a live quote.
    if gross is None:
        gross = 450000 if sponsor else 310000
    if deduct is None:
        deduct = 150000 if sponsor else 0
    top = 1704225 if sponsor else 0
    fee = 15000 if sponsor else 10000
    token = 754475 if sponsor else 0
    rent = 520150
    claim = digest("claim:" + name)
    row = dict(profile=tool.PROFILE, genesis=tool.GENESIS, mint=tool.MINT, claim=claim,
               gross_usdc=str(gross), deduct_usdc=str(deduct), retained_usdc=str(gross-deduct),
               top_up_lamports=str(top), network_fee_lamports=str(fee),
               receipt_lamports=str(rent), token_account_lamports=str(token),
               fee_payer="provider" if sponsor else "worker")
    expected = dict(claim=claim, gross_usdc=str(gross))
    free = 0 if sponsor else 900000
    before = dict(escrow_usdc="10000000", worker_usdc="0", payer_usdc="10000000" if sponsor else "0",
                  worker_lamports=str(free), receipt_lamports="0", token_account_lamports="0" if sponsor else "754475",
                  payer_lamports="5000000" if sponsor else "0")
    after = dict(escrow_usdc=str(int(before["escrow_usdc"])-gross), worker_usdc=str(gross-deduct),
                 payer_usdc=str(int(before["payer_usdc"])+deduct), receipt_lamports=str(rent),
                 token_account_lamports="754475", payer_lamports=str(5000000-top-fee) if sponsor else "0",
                 worker_lamports=str(free+top-rent-token-(0 if sponsor else fee)))
    quote = dict(observed="1800000000", expires="1800000060", terms=row.copy())
    observation = dict(receipt=digest("receipt:" + name), terms=row.copy(), before=before, after=after)
    return expected, quote, observation


def case(sponsor):
    expected, quote, data = sample(sponsor)
    args = dict(expected=expected, free_lamports=data["before"]["worker_lamports"],
                now=1800000001, max_age=45)
    forecast = tool.preview(encode(quote), encode(policy()), **args)
    # Here both views are deliberately the same fixture. Use observations from
    # separately checked providers in actual use.
    recovered = tool.reconcile(encode(data), encode(data), expected=expected,
                               prior_terms=forecast["terms_sha256"])
    return dict(quote=quote, policy=policy(), local=args, preview=forecast, example_view=data,
                replay=recovered)


if __name__ == "__main__":
    print(json.dumps({"synthetic_only": True, "provider": case(True), "worker": case(False)}, indent=2))
