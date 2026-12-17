"""Enumerate overlaps of two fictional readers, without signing or sending."""
from itertools import combinations
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sdk"))
from agentguild_payout_history import Hold, PayoutHistory, Revision


def schedules():
    for left in combinations(range(8), 4):
        a = iter("VPCH")
        b = iter("vpch")
        yield "".join(next(a) if i in left else next(b) for i in range(8))


def revision(host, sequence):
    return Revision("https://" + host + ".example", sequence, f"{sequence:064x}")


def run(first, second, order, a, b):
    """V read, P persist, C prepare, H local handoff. Lowercase is worker two."""
    held = [False, False]
    for event in order:
        i = int(event.islower())
        db, candidate = ((first, a), (second, b))[i]
        if held[i]:
            continue
        try:
            stage = event.upper()
            if stage == "V":
                known = db.highest(candidate.origin)
                if known is not None and known > candidate.sequence:
                    held[i] = True
            if stage == "P":
                db.remember_verified(candidate)
            if stage == "C":
                held[i] = db.highest(candidate.origin) != candidate.sequence
            if stage == "H":
                with db.at_handoff(candidate):
                    pass  # No authorisation or external effect.
        except Hold:
            held[i] = True
    return tuple(held)


def experiment():
    results = {}
    with TemporaryDirectory() as tmp:
        path, other = (Path(tmp) / name for name in ("one.db", "two.db"))
        pin, other_pin = PayoutHistory.create(path), PayoutHistory.create(other)
        first = PayoutHistory(path, pin)
        for case in ("rotated", "same_revision", "different_origin", "different_payer"):
            second = (PayoutHistory(other, other_pin) if case == "different_payer"
                      else PayoutHistory(path, pin))
            rows = dict(separate=0, read=0, persist=0, prepare=0, handoff=0)
            losses = 0
            n = 0
            for n, order in enumerate(schedules(), 1):
                site = f"r{n}-{case.replace('_', '-')}"
                a = revision(site, 5)
                b = revision(site + ("-other" if case == "different_origin" else ""),
                             5 if case == "same_revision" else 7)
                # Start both with an independent, synthetic prior revision.
                first.remember_verified(revision(site, 4))
                second.remember_verified(Revision(b.origin, 4, f"{4:064x}"))
                a_held, b_held = run(first, second, order, a, b)
                # Independent oracle. A newer revision only counts at publication.
                obsolete = case == "rotated" and order.index("p") < order.index("H")
                if obsolete:
                    rows["separate"] += 1
                    for key, last in (("read", "V"), ("persist", "P"), ("prepare", "C")):
                        rows[key] += int(order.index(last) < order.index("p"))
                    rows["handoff"] += int(not a_held)
                losses += int(a_held and not obsolete) + int(b_held)
            results[case] = dict(schedules=n, superseded_at_handoff=rows,
                                 current_lost_in_history=losses)
    return dict(mode="local simulation", results=results, authorized_actions=[])


if __name__ == "__main__":
    print(json.dumps(experiment(), indent=2))
