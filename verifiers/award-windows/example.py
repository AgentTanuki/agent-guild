"""Synthetic cases. The event times are seconds in a fictional epoch."""
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "sdk"))
import agentguild_award_windows as windows


def card(choices, *, at=19, window=(10,20), through=50, minimum=1, complete=True):
    return dict(version=1, window=list(window), through=through, min_awards=minimum,
                complete=complete, awards=[
                    dict(task="batch", rank=i, event="e"+str(i), at=at, positions=list(candidates))
                    for i,candidates in enumerate(choices,1)])


def regression():
    # Public Feed Research's fictional tie-breaker. Venue Y wins a tie.
    # Each venue has six baseline awards. X may have one more.
    rows = {"A": None, "B": 19}
    def naive(order):
        t = rows[order[0]]
        return "X" if t is not None and 10 <= t < 20 else "Y"

    first = [windows.review(card([[1]], at=t))["lower"] for t in (9,10,19,20,29,30)]
    next_period = [windows.review(card([[1]], at=t, window=(20,30)))["lower"]
                   for t in (9,10,19,20,29,30)]
    return dict(first_flag={order:naive(order) for order in ("AB","BA")},
                confirmed_at=20, tie_break="Y", winner="X" if first[3] else "Y",
                adjacent=[str(x)+str(y) for x,y in zip(first,next_period,strict=True)])


def run():
    examples = dict(
        before=card([[13,21]], through=12),
        straddles=card([[13,21]], through=20),
        both_inside=card([[13,21]], through=50),
        two_contenders=card([[1,2],[1,2]], through=1, minimum=2),
        missing_page=card([[21]], through=20, complete=False),
        boundary=card([[1]], at=20),
        second_period=card([[1]], at=20, window=(20,30)),
        impossible=card([[2],[2]]),
    )
    return dict(scheduler=regression(),
                cases={key:windows.review(v) for key,v in examples.items()})


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
