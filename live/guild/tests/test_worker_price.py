"""Exercise the pinned request through the same in-process HTTP and MCP adapters."""
import asyncio
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path

from fastapi.testclient import TestClient
from fastmcp import Client
import pytest

from app import main, mcp_server, payments, recovery, state, x402
from app.store import Store

ROOT = Path(__file__).resolve().parents[3]
SPEC = spec_from_file_location("ag_worker_price", ROOT / "sdk/agentguild_worker_price.py")
worker = module_from_spec(SPEC)
SPEC.loader.exec_module(worker)
SAMPLE = ROOT / "verifiers/worker-price/example.json"
EXPECTED = {
    "parent_metered": ("hold_without_lookup", "hold_may_charge"),
    "worker_metered": ("hold_without_lookup", "hold_may_charge"),
    "different_access": ("hold_without_lookup", "hold_unknown_price"),
    "older_parent": ("hold_without_lookup", "hold_unknown_price"),
    "both_checked": ("lookup_by_client_key", "verify_free_read_locally"),
    "refund_pending": ("hold_and_check_refund", None),
}


def test_worker_handoff_through_http_and_mcp(tmp_path, monkeypatch):
    db = Store(path=str(tmp_path / "worker.json"))
    for module in (main, mcp_server, state):
        monkeypatch.setattr(module, "store", db)

    def forbidden(*a, **k):
        pytest.fail("unexpected payment or feedback")

    monkeypatch.setattr(x402, "_facilitator", forbidden)
    monkeypatch.setattr(payments, "machine_envelope_request", forbidden)
    doc = json.loads(SAMPLE.read_bytes())
    opts = dict(context=doc["context_ascii"].encode(), valid_until=doc["valid_until"])

    async def exercise():
        reads = []
        async with Client(mcp_server.recovery_mcp) as peer:
            client = TestClient(main.app)
            for name, case in doc["cases"].items():
                raw = json.dumps({"attempts": [case["original"]]}).encode()
                packet, anchor = worker.prepare(raw, **opts)
                assert anchor.hex() == case["expected_digest_hex"]
                fee = case["local_observation"]
                params = dict(expected=anchor, local_fees={1: fee} if fee else {},
                              now=case["now"], clock_error=doc["clock_error"], **opts)
                received = json.dumps(case["received"]).encode()
                if name in ("dropped_field", "clock_margin"):
                    with pytest.raises(worker.Hold):
                        worker.resume(received, **params)
                    assert case["to_reconcile"] is None
                    continue
                assert json.loads(packet) == case["received"]
                body = json.loads(worker.resume(received, **params))
                assert body == case["to_reconcile"]
                reads.append(name)
                result = client.post("/payment-recovery/reconcile", json=body)
                assert result.status_code == 200
                answer = result.json()
                other = await peer.call_tool("guild_x402_reconcile", body, raise_on_error=False)
                assert not other.is_error and other.structured_content == answer
                assert answer["cost_credits"] == 0
                assert answer["authorizes_payment"] is answer["authorizes_replay"] is False
                row, = answer["decisions"]
                assert (row["action"], row.get("status_read")) == EXPECTED[name]
                if name == "refund_pending":
                    assert row["refund_check"] == "wait_for_wallet_transfer"
                    assert row["restores_budget"] is False and "delivery_check" not in row
        assert set(reads) == set(EXPECTED)

    asyncio.run(exercise())
    assert not db.billing_log and not db.demand_watches
    assert recovery.summary(db)["unclassified_reports"] == []


def test_original_omission_and_conservative_resume():
    doc = json.loads(SAMPLE.read_bytes())
    case = doc["cases"]["dropped_field"]
    # Demonstrate why omitting the optional flag changes the legacy suggestion.
    legacy = recovery.reconcile(recovery.Request.model_validate(case["received"]).attempts)
    assert legacy["decisions"][0]["action"] == "lookup_by_client_key"
    assert "status_read" not in legacy["decisions"][0]
    assert legacy["authorizes_payment"] is legacy["authorizes_replay"] is False
    row = case["original"]
    assert recovery.reconcile([recovery.Attempt(**row)])["decisions"][0]["action"] == "hold_without_lookup"


def test_schema_fields_and_value_domains():
    assert set(recovery.Attempt.model_fields) == worker._ALLOWED
    for key, values in worker._VALUES.items():
        assert set(recovery.Attempt.model_fields[key].annotation.__args__) == set(values)
    assert set(recovery.Request.model_fields) == {"attempts", "recipient_requires_provenance"}
