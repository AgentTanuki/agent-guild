"""Follow every advertised supplier action using a local FastAPI client."""
import re
import uuid

from fastapi.testclient import TestClient
import pytest

from app import main, reachability, state
from app.crypto import generate_keypair, sign_payload
from app.store import Store


@pytest.fixture(params=["json", "sqlite"])
def client(request, tmp_path, monkeypatch):
    monkeypatch.setenv("GUILD_STORE", request.param)
    monkeypatch.setenv("GUILD_STORE_PATH", str(tmp_path / "db.sqlite3"))
    local = Store(path=str(tmp_path / "store.json"))
    monkeypatch.setattr(state, "store", local)
    monkeypatch.setattr(main, "store", local)
    # A declaration with verify=false may never request an external check.
    monkeypatch.setattr(reachability, "_http_request_pinned",
                        lambda *a, **kw: pytest.fail("unexpected network request"))
    return TestClient(main.app)


def request(client, action, agent="", body=None, headers=None):
    path = action["path"].replace("{id}", agent)
    assert re.fullmatch(r"/[a-z0-9_/-]+", path)
    assert action["free"] is True
    return client.request(action["method"], path, json=body, headers=headers)


def registration(client, action, own_key):
    body = dict(action["body"], name="Local worker",
                capabilities=["topic-" + uuid.uuid4().hex[:8]])
    private = None
    if own_key:
        private, body["public_key"] = generate_keypair()
    response = request(client, action, body=body)
    assert response.status_code == 200
    account = response.json()
    assert account["custodial"] is not own_key
    assert account["capabilities"] == body["capabilities"]
    return account, private


def proof(account, private, rule, record):
    assert record["challenge"]["agent_did"] == account["did"]
    assert record["challenge"]["expires_at"] == record["expires_at"]
    cls = record[rule["select_by"]]
    choice = rule["cases"][cls]
    if private:
        assert cls == "key_control" and choice["algorithm"] == "Ed25519"
        assert choice["canonicalization"] == "JCS"
        return {}, {"signature": sign_payload(record[choice["signed_field"]], private)}
    assert cls == "credential_control" and choice["auth_header"] == "X-API-Key"
    return {choice["auth_header"]: account["api_key"]}, choice["body"]


def test_all_paths_match_one_openapi_operation(client):
    page = client.get("/demand/feed").json()
    route = page["supplier_path"]
    claim = route["claim_passport"]
    api = client.get("/openapi.json").json()["paths"]
    assert route["prove_identity"] == claim["prove_control"]
    assert "src" not in route["register"]["body"]
    assert claim["register"]["body"]["src"] == "passport_offer:demand_feed"
    assert claim["order"] == ["register", "prove_control", "fetch_passport"]
    actions = [item for group in (route, claim) for item in group.values()
               if isinstance(item, dict) and "path" in item]
    assert len(actions) == 8
    for item in actions:
        path = item["path"].replace("{id}", "{agent_id}")
        assert item["method"].lower() in api[path]
        assert not re.search(r"\s|[?#]|//", path)


@pytest.mark.parametrize("own_key", [False, True])
@pytest.mark.parametrize("path", ["claim_passport", "register"])
@pytest.mark.parametrize("replace", [False, True])
def test_follow_linked_proof(client, own_key, path, replace):
    feed = client.get("/demand/feed")
    route = feed.json()["supplier_path"]
    claim = route["claim_passport"]
    top = path == "register"
    reg = route["register"] if top else claim["register"]
    verify = route["prove_identity"] if top else claim["prove_control"]
    account, private = registration(client, reg, own_key)
    aid = account["id"]
    challenge = account["proof_challenge"]
    assert verify["challenge_from"] == "register.proof_challenge"
    if replace:
        renewal = route["renew_challenge"]
        headers = {} if own_key else {
            renewal["auth_header_if_custodial"]: account["api_key"]}
        fresh = request(client, renewal, aid, headers=headers)
        assert fresh.status_code == 200
        assert fresh.json()["challenge"] != challenge["challenge"]
        challenge = fresh.json()
    headers, body = proof(account, private, verify, challenge)
    result = request(client, verify, aid, body, headers)
    assert result.status_code == 200
    conduct = result.json()["proof_of_conduct"]
    assert conduct["proof_class"] == challenge["proof_class"]
    assert conduct["provenance"] == "guild_observed"
    address = claim["fetch_passport"]["path"].replace("{id}", aid)
    assert result.json()["passport"]["url"].endswith(address)
    credential = request(client, claim["fetch_passport"], aid)
    assert credential.status_code == 200
    assert credential.json()["credentialSubject"]["id"] == account["did"]
    verified = client.post("/credentials/verify", json=credential.json())
    assert verified.status_code == 200 and verified.json()["valid"]
    assert verified.json()["subject_did"] == account["did"]
    if account["api_key"]:
        assert account["api_key"] not in feed.text + result.text + credential.text


def test_declare_and_watch_are_explicit_separate_writes(client):
    route = client.get("/demand/feed").json()["supplier_path"]
    account, private = registration(client, route["register"], False)
    aid = account["id"]
    verify = route["prove_identity"]
    headers, body = proof(account, private, verify, account["proof_challenge"])
    assert request(client, verify, aid, body, headers).status_code == 200
    action = route["declare_endpoint"]
    assert action["auth_header_if_custodial"] in headers
    assert action["body"]["verify"] is False
    data = dict(action["body"], endpoint="https://worker.example/service")
    declaration = request(client, action, aid, data, headers)
    assert declaration.status_code == 200
    record = declaration.json()
    assert record["reachability_status"] == "declared_unverified"
    assert record["has_declared_endpoint"] and not record["invocation_supported"]
    watch = route["watch_demand"]
    assert watch["auth_header"] in headers
    interest = dict(watch["body"], capability="different-worker")
    reply = request(client, watch, aid, interest, headers)
    assert reply.status_code == 200 and reply.json()["watching"] == interest["capability"]
