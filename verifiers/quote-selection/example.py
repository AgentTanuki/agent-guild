import base64
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import secrets
import sys
from tempfile import TemporaryDirectory
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sdk"))
from agentguild_quote import binding, inspect_once, plan, screen, select
from agentguild_status import Hold, StatusJournal


def historical():
    # A minimal discovery wrapper around one expired public offer.
    vector = json.loads(Path(__file__).with_name("historical.json").read_bytes())
    header = base64.b64encode(json.dumps(vector["wrapper"]).encode()).decode()
    return dict(url=vector["wrapper"]["resource"]["url"], method="HEAD", status=402,
                payment_required=[header]), vector["capture_clock"]


def competition(path, journal_id, intent, read_head):
    # All workers share the same trusted host, plan, ID and disabled payment.
    journal = StatusJournal(path, journal_id)
    try:
        return inspect_once(journal, intent, "flags", read_head=read_head,
                            verified_free_read=True, payment_disabled=True, redirects_disabled=True)
    except Hold:
        return None


def example():
    # Fictional hints, equal fitness. No network requests. Only slot 0 maps
    # to flags in this exercise. No request adapter is provided for slot 1.
    hints = [["5000", None], ["0.009"]]
    choices = {g: select(hints, 10000, objective=g) for g in ("clarify", "confirm")}
    if choices["clarify"]["inspect_slot"] != 0:
        raise ValueError("hold")
    evidence, then = historical()
    calls = []

    def fixture(url):
        if evidence["url"] != url:
            raise ValueError("hold")
        calls.append(url)
        return evidence

    with TemporaryDirectory() as d:
        path = Path(d) / "reads.db"
        pinned = StatusJournal.create(path)
        journal = StatusJournal(path, pinned)
        intent = secrets.token_bytes(32)
        plan(journal, intent, "flags", deadline=int(time.time()) + 60)
        with ThreadPoolExecutor(max_workers=8) as team:
            replies = list(team.map(lambda _: competition(path, pinned, intent, fixture), range(8)))
        proof, = [r for r in replies if r is not None]
        count = journal.inspect(intent, binding(intent, "flags"))["reads"]
    if len(calls) != 1 or count != 1:
        raise ValueError("wrong read count")
    # Replay only. Live consumers must supply a fresh bounded clock.
    decisions = [screen("flags", n, observation=proof, clock=then) for n in (4999, 5000, 10000)]
    return dict(choices=choices, reservations=count, offline_fixture_calls=len(calls),
                network_requests=0, workers=len(replies), decisions_at_capture=decisions,
                historical_only=True)


if __name__ == "__main__":
    print(json.dumps(example(), indent=2))
