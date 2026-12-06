"""Backend-only bounded demo regression; no deployment/security-certification claim."""
from __future__ import annotations

import asyncio
import concurrent.futures
import copy
import hashlib
import json
import secrets
import threading
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

from arkheia_clearance import artifacts as A, wire
from arkheia_clearance.engine import ClearanceEngine, decode_reason, verify_permit
from arkheia_clearance.receipts import GENESIS, verify_chain
from arkheia_clearance.service import ClearanceService, UNAVAILABLE
from arkheia_clearance.u import WIRE_INT_MAX
from cps_backend.main import app
from cps_backend.routers import clearance
from cps_backend.services import clearance_demo as demo

EP = "/api/clearance/demo-verify"
JSON_HEADERS = {"content-type": "application/json"}


@pytest.fixture(autouse=True)
def isolated_demo_state(monkeypatch):
    # Never bootstrap the developer's actual production env during these tests.
    previous = clearance._service
    clearance.set_service(ClearanceService(None, 0))
    monkeypatch.setattr(demo, "admission", demo.DemoAdmission())
    yield
    clearance.set_service(previous)


@pytest.fixture
def client():
    return TestClient(app, raise_server_exceptions=False)


def post(client, scenario="compliant"):
    return client.post(EP, json={"scenario": scenario})


@pytest.mark.parametrize("scenario,decision,reason,amount", [
    ("compliant", "CLEARED", "OK", 4500),
    ("budget_escalation", "REJECTED", "BUDGET_ESCALATION", 250000),
    ("tampered_sig", "REJECTED", "REQUEST_SIG", 4500),
])
def test_real_scenario_crypto_audit_and_canonical_digests(client, monkeypatch, scenario, decision, reason, amount):
    engines, raw_requests, audit_keys = [], [], []
    real_engine = demo.ClearanceEngine

    class CapturedEngine(real_engine):
        def __init__(self, **kwargs):
            assert kwargs["ledger_path"] is None
            audit_keys.append(kwargs["audit_key"])
            super().__init__(**kwargs)
            engines.append(self)

        def verify_mandate(self, raw, headers=None):
            raw_requests.append(raw)
            return super().verify_mandate(raw, headers)

    monkeypatch.setattr(demo, "ClearanceEngine", CapturedEngine)
    r = post(client, scenario)
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    data = r.json()
    assert set(data) == {"schema", "demo", "scope", "execution_permitted", "scenario", "decision",
                         "verdict", "audited_reason_code", "policy_version", "canonical_receipt_sha256",
                         "canonical_request_sha256", "signature_verification", "demo_engine_public_key",
                         "receipt", "permit", "telemetry"}
    assert data["schema"] == demo.DEMO_SCHEMA
    assert data["demo"] is True and data["scope"] == "isolated-memory"
    assert data["execution_permitted"] is False and data["scenario"] == scenario
    assert data["decision"] == decision
    assert data["verdict"] == ("CLEARED" if reason == "OK" else reason)
    assert data["audited_reason_code"] == reason
    assert data["policy_version"] == "arkheia.mandate-aegis/1.0.1"
    assert data["signature_verification"] == {
        "lease_valid": True, "request_valid": scenario != "tampered_sig", "receipt_valid": True,
        "permit_valid": True if scenario == "compliant" else None}
    assert len(engines) == len(raw_requests) == len(audit_keys) == 1
    engine = engines[0]
    receipt = data["receipt"]
    request = wire.parse_body(raw_requests[0])
    assert A.to_bytes(request) == raw_requests[0]
    assert request["pool"] == str(amount) and request["lease"]["max_amount"] == "10000"
    assert request["tool_call"]["mcp_name"] == "demo.transfer"
    assert wire.ed25519_verify(request["lease"]["issuer"], request["lease"]["sig"],
                               wire.signing_input(wire.DOMAIN_LEASE, request["lease"], "sig"))
    assert wire.ed25519_verify(request["actor"], request["sig"],
                               wire.signing_input(wire.DOMAIN_MANDATE, request, "sig")) == (scenario != "tampered_sig")
    assert decode_reason(receipt, audit_keys[0]) == reason
    pub = data["demo_engine_public_key"]
    assert wire.hexstr(pub, 32) == engine.public_key_hex
    trusted = {wire.public_key_id(bytes.fromhex(pub)): pub}
    assert verify_chain([receipt], trusted) == {"valid": True, "length": 1,
                                               "head_hash": data["canonical_receipt_sha256"]}
    assert receipt["seq"] == 0 and receipt["prev_hash"] == GENESIS
    assert receipt["policy_version"] == data["policy_version"] and receipt["decision"] == decision
    assert data["canonical_receipt_sha256"] == hashlib.sha256(wire.jcs(receipt)).hexdigest()
    assert data["canonical_request_sha256"] == hashlib.sha256(raw_requests[0]).hexdigest() == receipt["request_hash"]
    altered = copy.deepcopy(receipt)
    altered["signature"]["value"] = "00" * 64
    assert not verify_chain([altered], trusted)["valid"]
    if scenario == "compliant":
        permit = data["permit"]
        assert permit["receipt_hash"] == data["canonical_receipt_sha256"]
        assert permit["pool"] == "4500"
        assert verify_permit(permit, pub, current_lamport=receipt["lamport"])
        assert not verify_permit(permit, pub, current_lamport=permit["expires_at"])
        assert not verify_permit(permit, "00" * 32, current_lamport=receipt["lamport"])
        altered_permit = copy.deepcopy(permit)
        altered_permit["pool"] = "4501"
        assert not verify_permit(altered_permit, pub, current_lamport=receipt["lamport"])
    else:
        assert data["permit"] is None
    assert audit_keys[0].hex() not in r.text


@pytest.mark.parametrize("body", [
    b"", b"{}", b"null", b"[]", b'["compliant"]', b'"compliant"', b'{',
    b'{"scenario":"unknown"}', b'{"scenario":"COMPLIANT"}', b'{"scenario":"compliant "}',
    b'{"scenario":null}', b'{"scenario":true}', b'{"scenario":1}', b'{"scenario":1.0}',
    b'{"scenario":NaN}', b'{"scenario":Infinity}', b'{"scenario":["compliant"]}',
    b'{"scenario":{"value":"compliant"}}', b'{"scenario":"compliant","amount_cents":4500}',
    b'{"scenario":"compliant","seed":"CALLER_SECRET"}',
    b'{"scenario":"compliant","scenario":"tampered_sig"}',
    b'{"scenario":"compliant","scen\\u0061rio":"compliant"}',
    b'{"scenario":"compliant"} {}', b'\xef\xbb\xbf{"scenario":"compliant"}',
    b'{"scenario":"\\ud800"}', b'{"scenario":"\xff"}',
])
def test_closed_strict_raw_schema(client, monkeypatch, body):
    def forbidden(*args):
        pytest.fail("invalid input reached demo crypto")

    monkeypatch.setattr(clearance, "_demo_work", forbidden)
    r = client.post(EP, content=body, headers=JSON_HEADERS)
    assert r.status_code == 400 and r.json() == {"error": "invalid_request"}
    assert r.headers["cache-control"] == "no-store"
    assert "CALLER_SECRET" not in r.text


@pytest.mark.parametrize("media", [None, "text/plain", "application/octet-stream", "application/problem+json", "text/json"])
def test_media_type_check(client, media):
    headers = {} if media is None else {"content-type": media}
    r = client.post(EP, content=b'{"scenario":"compliant"}', headers=headers)
    assert r.status_code == 415 and r.headers["cache-control"] == "no-store"


def test_json_media_parameters_and_exact_body_limit(client):
    base = b'{"scenario":"compliant"}'
    body = base + b" " * (demo.MAX_BODY_BYTES - len(base))
    r = client.post(EP, content=body, headers={"content-type": "Application/JSON; charset=utf-8"})
    assert r.status_code == 200
    r = client.post(EP, content=body + b" ", headers=JSON_HEADERS)
    assert r.status_code == 413 and r.headers["cache-control"] == "no-store"


def direct_request(chunks, headers=None):
    iterator = iter(chunks)
    calls = []

    async def receive():
        calls.append(1)
        chunk = next(iterator)
        return {"type": "http.request", "body": chunk, "more_body": True}

    request = Request({"type": "http", "method": "POST", "path": EP,
                       "headers": headers or [(b"content-type", b"application/json")]}, receive)
    return request, calls


def test_stream_stops_at_bound_without_reading_or_buffering_remainder(monkeypatch):
    request, calls = direct_request([b" " * 512, b" " * 512, b" ", b"never-read"])
    monkeypatch.setattr(clearance, "_demo_work", lambda _: pytest.fail("oversized input reached engine"))
    response = asyncio.run(clearance.demo_verify(request))
    assert response.status_code == 413 and len(calls) == 3
    assert response.headers["cache-control"] == "no-store"
    assert demo.admission.acquire() is None
    demo.admission.release()


@pytest.mark.parametrize("length,status", [(b"1025", 413), (b"9" * 100, 413), (b"-1", 400), (b"abc", 400)])
def test_content_length_rejected_before_stream(length, status):
    request, calls = direct_request([b"never-read"], [(b"content-type", b"application/json"),
                                                     (b"content-length", length)])
    response = asyncio.run(clearance.demo_verify(request))
    assert response.status_code == status and calls == []
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("header", [b"content-type", b"content-length"])
def test_ambiguous_duplicate_transport_headers_rejected(header):
    headers = [(b"content-type", b"application/json")]
    headers += [(header, b"application/json")] if header == b"content-type" else [(header, b"0"), (header, b"1")]
    request, calls = direct_request([b"never-read"], headers)
    response = asyncio.run(clearance.demo_verify(request))
    assert response.status_code == (415 if header == b"content-type" else 400)
    assert calls == []


def test_body_timeout_and_stream_disconnect_release_slots(monkeypatch):
    monkeypatch.setattr(demo, "BODY_TIMEOUT_SECONDS", 0.01)

    async def slow_receive():
        await asyncio.sleep(1)
        return {"type": "http.request", "body": b"{}", "more_body": False}

    scope = {"type": "http", "method": "POST", "path": EP, "headers": [(b"content-type", b"application/json")]}
    response = asyncio.run(clearance.demo_verify(Request(scope, slow_receive)))
    assert response.status_code == 408 and response.headers["cache-control"] == "no-store"

    async def disconnected():
        return {"type": "http.disconnect"}

    response = asyncio.run(clearance.demo_verify(Request(scope, disconnected)))
    assert response.status_code == 400 and response.headers["cache-control"] == "no-store"
    assert demo.admission.acquire() is None
    demo.admission.release()


def test_per_worker_rate_bucket_is_scalar_bounded_and_refills(client, monkeypatch):
    now = [100.0]
    gate = demo.DemoAdmission(capacity=2, refill_per_second=0.5, concurrency=2, clock=lambda: now[0])
    monkeypatch.setattr(demo, "admission", gate)
    assert post(client).status_code == 200
    assert post(client, "budget_escalation").status_code == 200
    request, calls = direct_request([b"never-read"])
    response = asyncio.run(clearance.demo_verify(request))
    assert response.status_code == 429 and calls == []
    assert response.headers["cache-control"] == "no-store" and response.headers["retry-after"] == "2"
    now[0] += 2
    assert post(client, "tampered_sig").status_code == 200
    assert post(client).status_code == 429
    now[0] += 10000
    assert post(client).status_code == 200 and post(client).status_code == 200
    assert post(client).status_code == 429
    assert not any(isinstance(v, (dict, list, set)) for v in vars(gate).values())


def test_invalid_attempts_consume_worker_tokens(client, monkeypatch):
    monkeypatch.setattr(demo, "admission", demo.DemoAdmission(capacity=1))
    assert client.post(EP, content=b"{}").status_code == 415
    assert post(client).status_code == 429


def test_nonblocking_concurrency_limit_no_crypto_queue(client, monkeypatch):
    entered, finish = threading.Event(), threading.Event()
    gate = demo.DemoAdmission(concurrency=1)
    monkeypatch.setattr(demo, "admission", gate)
    real_work = clearance._demo_work
    calls = []

    def blocked_work(scenario):
        calls.append(scenario)
        entered.set()
        assert finish.wait(5)
        return real_work(scenario)

    monkeypatch.setattr(clearance, "_demo_work", blocked_work)
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(post, client)
        try:
            assert entered.wait(5)
            second = pool.submit(post, client, "budget_escalation").result(timeout=2)
            assert second.status_code == 503 and second.json() == {"error": "demo_busy"}
            assert second.headers["cache-control"] == "no-store" and second.headers["retry-after"] == "1"
            assert calls == ["compliant"]
        finally:
            finish.set()
        assert first.result(timeout=5).status_code == 200
    assert post(client).status_code == 200


@pytest.mark.parametrize("fault", ["engine", "chain", "permit", "audit"])
def test_demo_faults_fail_closed_no_secret_detail_and_release_slots(client, monkeypatch, fault):
    with monkeypatch.context() as m:
        if fault == "engine":
            def fail(**kwargs):
                raise RuntimeError("PRIVATE_SECRET_EXCEPTION")
            m.setattr(demo, "ClearanceEngine", fail)
        elif fault == "chain":
            m.setattr(demo, "verify_chain", lambda *args: {"valid": False})
        elif fault == "permit":
            m.setattr(demo, "verify_permit", lambda *args, **kwargs: False)
        else:
            m.setattr(demo, "decode_reason", lambda *args: None)
        r = post(client)
        assert r.status_code == 503 and r.json() == {"error": "demo_unavailable"}
        assert r.headers["cache-control"] == "no-store"
        assert "PRIVATE_SECRET" not in r.text and "receipt" not in r.json()
    assert post(client).status_code == 200


def test_fresh_keys_audit_and_memory_ledger_every_request_no_private_export_or_files(client, monkeypatch, tmp_path):
    engines, signers, audits = [], [], []
    fresh = demo._fresh_signer
    real_engine = demo.ClearanceEngine

    class NoPrivateExport:
        def __init__(self, key):
            self.key = key

        def sign(self, message):
            return self.key.sign(message)

        def private_bytes(self, *args, **kwargs):
            pytest.fail("demo exported private material")

        private_bytes_raw = private_bytes

    def signer():
        s = fresh()
        signers.append(s.public_hex)
        return wire.Signer(NoPrivateExport(s._key), s.public_hex)

    def engine(**kwargs):
        audits.append(kwargs["audit_key"])
        assert kwargs["ledger_path"] is None
        e = real_engine(**kwargs)
        engines.append(e)
        return e

    monkeypatch.setattr(demo, "_fresh_signer", signer)
    monkeypatch.setattr(demo, "ClearanceEngine", engine)
    monkeypatch.chdir(tmp_path)
    outputs = [post(client, s) for s in demo.SCENARIOS]
    assert all(r.status_code == 200 for r in outputs)
    assert len(set(signers)) == 9 and len(set(audits)) == 3
    assert len({r.json()["demo_engine_public_key"] for r in outputs}) == 3
    assert len({r.json()["canonical_request_sha256"] for r in outputs}) == 3
    assert all(e._ledger.path is None and len(e.records()) == 1 for e in engines)
    assert list(tmp_path.iterdir()) == []

    def check_keys(value):
        if isinstance(value, dict):
            assert not any(part in k.lower() for k in value for part in ("private", "seed", "audit_key", "secret"))
            for child in value.values():
                check_keys(child)
        elif isinstance(value, list):
            for child in value:
                check_keys(child)

    for r in outputs:
        check_keys(r.json())
        assert all(a.hex() not in r.text for a in audits)


@pytest.mark.parametrize("persistent", [False, True])
def test_configured_production_state_head_trust_and_jsonl_unchanged(client, monkeypatch, tmp_path, world, persistent):
    # These are disposable test production files, never actual configured secrets.
    seed_hex, audit_hex = secrets.token_hex(32), secrets.token_hex(32)
    (tmp_path / "seed").write_text(seed_hex)
    (tmp_path / "audit").write_text(audit_hex)
    (tmp_path / "trust.json").write_text(json.dumps({"custos_issuers": [world.issuer.public_hex],
        "sensors": [world.sensor.public_hex], "release_authorities": [world.humans[0].public_hex]}))
    for key, value in {
        "ARKHEIA_CLEARANCE_SIGNING_SEED_FILE": str(tmp_path / "seed"),
        "ARKHEIA_CLEARANCE_AUDIT_KEY_FILE": str(tmp_path / "audit"),
        "ARKHEIA_CLEARANCE_TRUST_FILE": str(tmp_path / "trust.json"),
        "ARKHEIA_CLEARANCE_LEDGER": "jsonl:" + str(tmp_path / "chain.jsonl") if persistent else "memory",
        "ARKHEIA_CLEARANCE_FLOOR_MS": "0",
    }.items():
        monkeypatch.setenv(key, value)
    clearance.set_service(None)
    prod = clearance.get_service().engine
    assert isinstance(prod, ClearanceEngine)
    actor = world.agent("production-unchanged")
    request = world.mandate(actor, world.lease(actor, issued=0), t=1, tag="before-demo")
    assert prod.verify_mandate(A.to_bytes(request)).status == 200
    snapshot = copy.deepcopy(prod.head_snapshot())
    records = copy.deepcopy(prod.records())
    attrs = ("_clock", "_mem", "_qhash", "_floor", "_used_mandates", "_used_nonces", "_last_cleared", "_last_obs",
             "custos_issuers", "sensors", "release_authorities", "sig_verifications")
    state = {name: copy.deepcopy(getattr(prod, name)) for name in attrs}
    files = {path.name: path.read_bytes() for path in tmp_path.iterdir()}
    head_wire = client.get("/api/clearance/head").content
    for scenario in demo.SCENARIOS:
        r = post(client, scenario)
        assert r.status_code == 200
        data = r.json()
        assert data["telemetry"] == {"available": True, "policy_version": snapshot["policy_version"],
                                      "lamport": snapshot["lamport"], "length": snapshot["length"],
                                      "chain_head": snapshot["head_hash"]}
        assert data["demo_engine_public_key"] != prod.public_key_hex
        assert seed_hex not in r.text and audit_hex not in r.text
    assert prod.head_snapshot() == snapshot and prod.records() == records
    assert {name: getattr(prod, name) for name in attrs} == state
    assert {path.name: path.read_bytes() for path in tmp_path.iterdir()} == files
    assert client.get("/api/clearance/head").content == head_wire
    head = json.loads(head_wire)
    assert set(head) == {"engine_public_key", "public_key_id", "head_hash", "length",
                         "lamport", "policy_version", "chain_head", "receipt_count"}
    assert head["chain_head"] == head["head_hash"]
    assert head["receipt_count"] == head["length"]


@pytest.mark.parametrize("fault", ["unconfigured", "bootstrap", "head"])
def test_demo_available_with_null_telemetry_when_production_unavailable(client, monkeypatch, fault):
    if fault == "bootstrap":
        def fail():
            raise RuntimeError("production unavailable secret detail")
        monkeypatch.setattr(clearance, "get_service", fail)
    elif fault == "head":
        def fail():
            raise RuntimeError("head unavailable")
        clearance.set_service(SimpleNamespace(engine=SimpleNamespace(head_snapshot=fail)))
    for scenario in demo.SCENARIOS:
        r = post(client, scenario)
        assert r.status_code == 200 and r.json()["telemetry"] == demo.unavailable_telemetry()
        assert "secret detail" not in r.text


@pytest.mark.parametrize("field,value", [
    ("policy_version", None), ("lamport", True), ("lamport", -1), ("lamport", WIRE_INT_MAX + 1),
    ("length", 1.0), ("length", -1), ("head_hash", "F" * 64), ("head_hash", "bad"),
])
def test_invalid_live_telemetry_is_unavailable_not_fabricated(field, value):
    head = {"policy_version": "live-policy", "lamport": 2, "length": 1, "head_hash": "a" * 64}
    head[field] = value
    service = SimpleNamespace(engine=SimpleNamespace(head_snapshot=lambda: head))
    assert demo.read_telemetry(service) == demo.unavailable_telemetry()


def test_existing_unconfigured_endpoint_contracts_remain_opaque(client):
    for path in ("/api/mandate/verify", "/api/aegis/evaluate", "/api/clearance/head"):
        r = client.get(path) if path.endswith("head") else client.post(path, content=b"{}", headers={"Content-Type": "application/json"})
        assert r.status_code == 503 and r.content == UNAVAILABLE
        assert r.headers["cache-control"] == "no-store"


def test_backend_permit_verifier_receives_current_demo_lamport(client, monkeypatch):
    calls = []
    real_verify = demo.verify_permit

    def verify(permit, public_hex, *, current_lamport=None):
        calls.append(current_lamport)
        return real_verify(permit, public_hex, current_lamport=current_lamport)

    monkeypatch.setattr(demo, "verify_permit", verify)
    r = post(client)
    assert r.status_code == 200 and calls == [r.json()["receipt"]["lamport"]]
    assert post(client, "budget_escalation").status_code == 200
    assert post(client, "tampered_sig").status_code == 200
    assert len(calls) == 1


@pytest.mark.parametrize("method", ["get", "head", "put", "patch", "delete", "options", "trace", "connect"])
def test_demo_wrong_methods_no_store(client, method):
    r = client.request(method.upper(), EP)
    assert r.status_code == 405 and r.headers["cache-control"] == "no-store"
    assert r.headers["allow"] == "POST"


def test_openapi_documents_raw_closed_scenario_body(client):
    operation = client.get("/openapi.json").json()["paths"][EP]["post"]
    body = operation["requestBody"]
    assert body["required"] is True
    assert set(body["content"]) == {"application/json"}
    schema = body["content"]["application/json"]["schema"]
    assert schema["type"] == "object" and schema["additionalProperties"] is False
    assert schema["required"] == ["scenario"]
    assert schema["properties"]["scenario"] == {"type": "string", "enum": list(demo.SCENARIOS)}
    assert {"200", "400", "408", "413", "415", "429", "503"} <= set(operation["responses"])
