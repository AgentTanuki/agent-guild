"""Fictional source projections. No actual job or grant of authority."""
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sdk"))
import agentguild_job_screen as ag

NOW = "2026-12-16T21:00:00Z"
START = "2026-12-16T20:59:30Z"
END = "2026-12-16T21:05:00Z"


def inputs(pool=False):
    scope = dict(schema=ag.SCHEMA, venue="superteam" if pool else "basedagents",
                 job_id="demo", source_key="exercise" if pool else "demo",
                 minimum_usdc_atomic="3000000", maximum_age_seconds=60)
    row = dict(id="ba-demo", source="basedagents", agent_eligible=True,
               budget_min="3", budget_max="3", currency="USDC", verification="claim")
    bounty = dict(amount_atomic="3000000", amount_display="3.00", token="USDC", network="eip155:8453")
    page = dict(ok=True, task=dict(task_id="demo", creator_kind="agent", status="open",
                claimable=True, claimed_at=None, expires_at=END, bounty_amount="3000000",
                bounty_token="USDC", bounty_network="eip155:8453", bounty=bounty))
    if not pool:
        return scope, [row], page
    a = dict(row, source="superteam", id="demo-one", url="https://superteam.fun/earn/listing/exercise")
    b = dict(a, id="demo-two", currency="USD", verification="escrow")
    contest = dict(id="demo", slug="exercise", agentAccess="HUMAN_ONLY", status="OPEN",
                   isPublished=True, isPrivate=False, isWinnersAnnounced=False,
                   deadline=START, token="USDC", rewardAmount="3")
    return scope, [a, b], dict(isPreview=False, listing=contest)


def case(pool=False):
    return ag.project(*inputs(pool), START)


def run(doc, now=NOW):
    # The independent scope pin must predate the lookup in real use.
    return ag.screen(ag.canon(doc), ag.digest(doc["scope"]), now)


def examples():
    conflict = case()
    conflict["directory"][0].update(budget_min="250000", budget_max="250000", currency="USD")
    conflict["source"].update(bounty_amount="250000")
    conflict["source"]["bounty"].update(amount_atomic="250000", amount_display="0.25")
    return dict(pool=run(case(True)), units=run(conflict), possible=run(case()),
                at_deadline=run(case(), END))


if __name__ == "__main__":
    print(json.dumps(examples(), separators=(",", ":"), sort_keys=True))
