"""Five synthetic jobs and two fictional observations. Running this file is offline."""
from copy import deepcopy
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sdk"))
from agentguild_awards import (CLAIMED, HUB, TOKEN, PROVIDERS, SCHEME, TRANSFER, compare, word)

T = 1_800_000_000
WORKER = 0x123456
POSTER = 0x123457


def bounty(i, state, worker=WORKER, poster=POSTER, gross=20_000_000):
    parts = [101+i, gross, 605, poster, T-2400, T-1800, 0, 1000, T+1000,
             int(SCHEME, 16), 77, 78, 416, state, worker if state == 1 else 0,
             4, T-1900 if state else 0, 160, 0]
    return "0x" + "".join(word(v)[2:] for v in parts)


def payment(i=0, *, block=39, tx=815, pos=1, log=9, worker=WORKER, amount=18_000_000):
    ts = T-15
    header = dict(hash=word(block+500), number=hex(block), timestamp=hex(ts),
                  transactions=[word(42)]*pos+[word(tx)])
    group = dict(transactionHash=word(tx), transactionIndex=hex(pos), blockHash=header["hash"],
                 blockNumber=header["number"])
    fields = dict(**group, data=word(amount), removed=False, blockTimestamp=hex(ts))
    transfer = dict(**fields, address=TOKEN, topics=[TRANSFER, word(int(HUB, 16)), word(worker)],
                    logIndex=hex(log))
    claim = dict(**fields, address=HUB, topics=[CLAIMED, word(i), word(worker)], logIndex=hex(log+1))
    receipt = dict(**group, status="0x1", to=HUB, logs=[transfer, claim])
    return dict(block=header, receipt=receipt)


def examples():
    config = dict(ESCROW_TOKEN=word(int(TOKEN, 16)), ESCROW_TOKEN_DECIMALS=word(6),
                  BPS_DENOMINATOR=word(10_000), bountyCount=word(5),
                  payoutScheme=word(int(SCHEME, 16)), paused=word(0))
    jobs = [
        dict(id=0, bounty=bounty(0, 1), claimed=word(18_000_000), payment=payment()),
        dict(id=1, bounty=bounty(1, 1), claimed=word(0), payment=None),
        dict(id=2, bounty=bounty(2, 1, poster=WORKER), claimed=word(18_000_000), payment=None),
        dict(id=3, bounty=bounty(3, 2), claimed=None, payment=None),
        dict(id=4, bounty=bounty(4, 0), claimed=None, payment=None),
    ]
    data = dict(chain="0x2105", finalized=hex(41), head=dict(number=hex(40), hash=word(540),
                timestamp=hex(T)), config=config, jobs=jobs)
    return [dict(provider=p, **deepcopy(data)) for p in PROVIDERS]


def pin(i):
    return word(101+i), "0x%040x" % WORKER


def check():
    a, b = examples()
    whole = compare(a, b, now=T+1)
    subset = compare(a, b, now=T+1, pins={0: pin(0), 1: pin(1)})
    wrong = compare(a, b, now=T+1, pins={1: pin(0)})
    b["jobs"][0]["payment"]["receipt"]["logs"][0]["removed"] = True
    changed = compare(a, b, now=T+1)
    want = dict(gross_awards=60_000_000, allocated=54_000_000, matched=18_000_000,
                counter_zero=18_000_000, without_receipt=18_000_000)
    if whole.get("totals") != want or subset.get("totals", {}).get("allocated") != 36_000_000:
        raise ValueError("unexpected allocation")
    if wrong.get("state") != "hold" or changed.get("state") != "hold":
        raise ValueError("failed control")
    return dict(synthetic=True, all_jobs=whole, two_local_pins=subset,
                mismatched_order=wrong, removed_log=changed)


if __name__ == "__main__":
    print(json.dumps(check(), sort_keys=True, indent=2))
