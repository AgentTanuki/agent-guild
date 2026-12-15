"""Run with Python 3.10+. No dependency or network access."""
from datetime import datetime
from itertools import permutations
import json
from closeout import compare


def tick(day, hour=0):
    return int(datetime.fromisoformat(f"2027-01-{day:02}T{hour:02}:00:00+00:00").timestamp())


close = dict(case=11, first=1, successor=2, cutoff=tick(14,23), released=tick(15),
             accepted=tick(16,8), destinations=[1,2,3], policy="return_if_displaced")
paid = dict(kind="payment", case=11, order=1, event=53, earliest=tick(14,12),
            latest=tick(14,12), learned=tick(16,9))
now = tick(16,12)
revision = compare(close,[paid],now)["correction"]


def delivery(copy, kind, hour, **fields):
    return {**dict(kind=kind, case=11, copy=copy, revision=revision,
                   attempt=1, at=tick(16,hour)), **fields}


def expect(ok):
    if not ok:
        raise AssertionError("unexpected comparison")


def run():
    initial = compare(close, [], tick(16,8))
    seen = compare(close, [paid], now)
    expect(initial["original"] == seen["original"] and initial["first_payment"] == "unknown")
    expect(seen["first_payment"] == "by_cutoff" and seen["remedy"] == "return_due_under_fixture")
    unresolved = compare(dict(close,policy="unresolved"), [paid], now)
    expect(unresolved["first_payment"] == "by_cutoff" and unresolved["remedy"] == "unresolved")
    edge = dict(paid,earliest=close["cutoff"],latest=close["cutoff"])
    expect(compare(close,[edge],now)["first_payment"] == "by_cutoff")
    later = dict(paid,earliest=tick(15),latest=tick(15))
    crossing = dict(paid,latest=tick(15))
    expect(compare(close,[later],now)["first_payment"] == "after_cutoff")
    expect(compare(close,[crossing],now)["first_payment"] == "uncertain")
    sent = [delivery(i,"sent",10) for i in [1,2,3]]
    applied = [delivery(i,"applied",11) for i in [1,2,3]]
    pending = [paid,*sent,applied[0],delivery(3,"unreachable",11)]
    open_result = compare(close,pending,now)
    expect([r["state"] for r in open_result["copies"]] == ["applied","sent","unreachable"])
    expect(not open_result["all_applied"])
    stale = dict(applied[1],revision=unresolved["correction"])
    duplicate = compare(close, [*pending,stale,stale,*[applied[0]]*8], now)
    expect(duplicate == dict(open_result,other_revisions=1))
    retry = [delivery(3,"sent",11,attempt=2),delivery(3,"applied",12,attempt=2)]
    expect(compare(close,[*pending,applied[1],*retry],now)["all_applied"])
    complete = [paid,*sent,*applied]
    expected = compare(close,complete,now)
    expect(expected["all_applied"] and compare(close,complete*8,now) == expected)
    count = 0
    for seq in permutations(complete):
        expect(compare(close,list(seq),now) == expected)
        count += 1
    expect(count == 5040)
    for result in (initial,seen,unresolved,expected,open_result):
        expect(result["successor"] == "preserve_existing_booking")
        expect(result["original_at_cutoff"] == "receipt_unconfirmed")
        expect(not any(v for k,v in result.items() if k.startswith("authorizes_")))
        expect(not result["wallet_return_verified"])

    rejected = 0
    for events in ([dict(paid,case=5)], [dict(paid,order=2)], [dict(paid,learned=close["accepted"])],
                   [paid,later], [paid,dict(paid,event=54)], [paid,applied[0]], [paid,dict(sent[0],copy=5)],
                   [paid,dict(sent[0],copy=True)], [paid,dict(sent[0],at=tick(16,8))],
                   [paid,sent[0],dict(applied[0],attempt=2)],
                   [paid,sent[0],dict(applied[0],at=tick(16,9))],
                   [paid,*sent,*applied,delivery(2,"unreachable",11)],
                   [paid,*sent,dict(applied[0],at=tick(17))],
                   [paid,sent[0],dict(sent[0],at=tick(16,11))], [paid]*129):
        try:
            compare(close,events,now)
        except ValueError:
            rejected += 1
        else:
            raise AssertionError("invalid record accepted")
    return dict(close=close,payment=paid,as_of=now,seen_after_rebooking=open_result,
                complete=expected,windows=["by_cutoff","after_cutoff","uncertain"],
                permutations=count,rejected=rejected)


if __name__ == "__main__":
    print(json.dumps(run(),sort_keys=True,indent=2))
