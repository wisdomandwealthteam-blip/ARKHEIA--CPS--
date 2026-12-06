"""Production pretrust is independent of golden policy and offline/demo audits."""
from __future__ import annotations

import asyncio
import copy
import json

import pytest
from starlette.requests import Request

from arkheia_clearance import artifacts as A, wire
from arkheia_clearance.aegis import X_STAR
from arkheia_clearance.engine import AEGIS_EP, MANDATE_EP, decode_reason, verify_permit
from arkheia_clearance.ingress import (Admission, DOMAIN_INGRESS, MAX_REJECTION_RECORDS,
                                      NANOSECONDS, TrustedIngress, decode_ingress_reason)
from arkheia_clearance.service import ClearanceService, engine_from_env
from cps_backend.routers import clearance


def send(service, obj, path=MANDATE_EP, headers=None):
    return service.dispatch("POST", path, A.to_bytes(obj) if isinstance(obj, dict) else obj, headers)


def test_garbage_flood_cannot_expire_or_quarantine_valid_lease(h, tmp_path):
    actor = h.w.agent("legitimate-lease")
    lease = h.w.lease(actor, issued=0, ttl=10)
    service = ClearanceService(h.e, 0)
    now = [0]
    service.admission = Admission(clock=lambda: now[0])
    status, _, body = send(service, h.w.mandate(actor, lease, t=1, tag="before-flood"))
    assert status == 200
    permit = json.loads(body)["permit"]
    snapshot = h.e.head_snapshot()
    root_quota = service.ingress.quota(h.w.issuer.public_hex)
    tokens = root_quota.tokens
    signatures = h.e.sig_verifications
    bad = h.w.mandate(actor, lease, t=2, tag="forged")
    bad["sig"] = "00" * 64
    unknown = h.w.agent("untrusted-issuer")
    rogue = h.w.mandate(actor, h.w.lease(actor, issued=0, issuer=unknown), t=2, tag="untrusted")
    for i in range(1000):
        raw = (b"{}", b"\xff", A.to_bytes(bad), A.to_bytes(rogue))[i % 4]
        assert send(service, raw)[0] in {403, 429}
    assert h.e.head_snapshot() == snapshot
    assert h.e.sig_verifications == signatures  # no untrusted kernel work
    assert root_quota.tokens == tokens  # forged identity never consumes root quota
    assert h.e.state_of(actor.public_hex) != X_STAR
    assert verify_permit(permit, h.e.public_key_hex, current_lamport=h.e.clock)
    assert len(service.ingress.rejection_records()) <= MAX_REJECTION_RECORDS
    now[0] += 10 * NANOSECONDS  # bounded outer ingress rate recovers independently
    assert send(service, h.w.mandate(actor, lease, t=3, tag="after-flood"))[0] == 200
    assert len(h.e.records()) == 2


@pytest.mark.parametrize("kind", ["mandate", "observation", "release"])
def test_tampered_or_unknown_signer_cannot_mutate_authority(h, kind):
    service = ClearanceService(h.e, 0)
    actor = h.w.agent("victim")
    path = MANDATE_EP
    if kind == "mandate":
        obj = h.w.mandate(actor, h.w.lease(actor, issued=0), t=1, tag="bad")
        obj["sig"] = "00" * 64
    elif kind == "observation":
        path = AEGIS_EP
        obj = h.w.observe(actor, t=1, sensor=h.w.agent("rogue-sensor"), scope_violations=1)
    else:
        path = AEGIS_EP
        obj = h.w.release(actor, "00" * 32, t=1, tag="rogue-release", approvers=[h.w.agent("rogue-authority")])
    before = h.e.head_snapshot()
    assert send(service, obj, path)[0] == 403
    assert h.e.head_snapshot() == before and h.e.records() == []
    assert h.e.state_of(actor.public_hex) != X_STAR
    assert len(service.ingress.rejection_records()) == 1


def test_authenticated_denial_still_commits_and_quarantines(h):
    service = ClearanceService(h.e, 0)
    actor = h.w.agent("authorized-over-cap")
    obj = h.w.mandate(actor, h.w.lease(actor, issued=0, max_amount=10), t=1, tag="over-cap", pool=11)
    status, _, body = send(service, obj, headers={"Mcp-Name": "wrong"})
    assert status == 403
    rec = h.e.records()[-1]
    assert rec["lamport"] == 2 and h.e.clock == 2
    assert rec["decision_core"]["effects"]["quarantined"] == [actor.public_hex]
    assert decode_reason(rec, h.w.audit_key) == "MCP_HEADER_MISMATCH"
    assert json.loads(body)["receipt_hash"] == wire.sha256_hex(wire.jcs(rec))
    assert service.ingress.rejection_records() == []


def test_authenticated_sensor_regression_retains_denial_audit(h):
    service = ClearanceService(h.e, 0)
    actor = h.w.agent("sensor-subject")
    obj = h.w.observe(actor, t=1)
    assert send(service, obj, AEGIS_EP)[0] == 200
    assert send(service, obj, AEGIS_EP)[0] == 403
    assert len(h.e.records()) == 2 and h.e.clock == 3
    assert decode_reason(h.e.records()[-1], h.w.audit_key) == "OBS_REGRESSION"


def test_bounded_rejection_ring_has_separate_signed_domain_and_no_raw_input(h):
    ingress = TrustedIngress(h.e)
    for _ in range(1000):
        ingress.reject(MANDATE_EP, b"synthetic-private-credential", "STRUCT")
    records = ingress.rejection_records()
    assert len(records) == MAX_REJECTION_RECORDS
    rec = records[-1]
    assert decode_ingress_reason(rec, h.w.audit_key) == "STRUCT"
    assert decode_ingress_reason(rec, b"\x00" * 32) is None
    assert wire.ed25519_verify(h.e.public_key_hex, rec["signature"]["value"],
                              wire.signing_input(DOMAIN_INGRESS, rec, "signature"))
    assert b"synthetic-private-credential" not in wire.jcs(records)
    assert h.e.clock == 0 and h.e.records() == []


def test_quota_cardinality_is_only_configured_trust_and_garbage_cannot_add_principals(h):
    service = ClearanceService(h.e, 0)
    before = set(service.ingress._quotas)
    for i in range(1000):
        send(service, b"{}", headers={"X-Forwarded-For": str(i), "X-API-Key": str(i)})
    assert set(service.ingress._quotas) == before
    assert len(before) == len(h.e.custos_issuers | h.e.sensors | h.e.release_authorities)


def test_integer_token_bucket_and_nonqueued_gate_recover_without_client_map():
    now = [0]
    gate = Admission(capacity=2, refill_per_second=1, concurrency=1, clock=lambda: now[0])
    assert gate.acquire() is None
    assert gate.acquire() == "busy"  # no queue; failed attempts consume bounded quota
    assert gate.acquire() == "rate_limited"
    gate.release()
    now[0] += NANOSECONDS
    assert gate.acquire() is None
    gate.release()
    assert all(not isinstance(v, dict) for v in vars(gate).values())


def test_environment_engine_direct_entry_also_pretrusts_without_creating_ledger(h, tmp_path):
    seed = tmp_path / "seed"
    audit = tmp_path / "audit"
    trust = tmp_path / "trust"
    seed.write_text("11" * 32)
    audit.write_text("22" * 32)
    trust.write_text(json.dumps({"custos_issuers": [h.w.issuer.public_hex], "sensors": [], "release_authorities": []}))
    ledger = tmp_path / "authority.jsonl"
    engine = engine_from_env({"ARKHEIA_CLEARANCE_SIGNING_SEED_FILE": str(seed),
        "ARKHEIA_CLEARANCE_AUDIT_KEY_FILE": str(audit), "ARKHEIA_CLEARANCE_TRUST_FILE": str(trust),
        "ARKHEIA_CLEARANCE_LEDGER": "jsonl:" + str(ledger)})
    for _ in range(256):
        assert engine.verify_mandate(b"{}").status == 403
    assert engine.clock == 0 and engine.records() == [] and not ledger.exists()


def make_request(receive, headers=()):
    return Request({"type": "http", "method": "POST", "path": MANDATE_EP,
        "scheme": "http", "server": ("test", 80), "query_string": b"", "headers":
        [(b"content-type", b"application/json"), *headers]}, receive=receive)


@pytest.fixture
def mounted(h, monkeypatch):
    old = clearance._service
    clearance.set_service(ClearanceService(h.e, 0))
    monkeypatch.setattr(clearance, "admission", Admission())
    try:
        yield h
    finally:
        clearance.set_service(old)


@pytest.mark.parametrize("declared", [b"65537", b"999999999999999999999999999999999"])
def test_oversized_declared_body_rejected_before_any_receive(mounted, declared):
    calls = []
    async def receive():
        calls.append(1)
        raise AssertionError("body must not be buffered")
    response = asyncio.run(clearance._dispatch(make_request(receive, [(b"content-length", declared)]), "POST"))
    assert response.status_code == 413 and calls == [] and mounted.e.records() == []


def test_chunked_oversize_stops_reading_before_remaining_body(mounted):
    calls = []
    async def receive():
        calls.append(1)
        if len(calls) == 3:
            raise AssertionError("unbounded remainder was consumed")
        return {"type": "http.request", "body": b"x" * 32769, "more_body": True}
    response = asyncio.run(clearance._dispatch(make_request(receive), "POST"))
    assert response.status_code == 413 and len(calls) == 2 and mounted.e.records() == []


def test_65536_body_is_admitted_to_strict_parse_not_truncated(mounted):
    delivered = False
    async def receive():
        nonlocal delivered
        assert not delivered
        delivered = True
        return {"type": "http.request", "body": b"x" * 65536, "more_body": False}
    response = asyncio.run(clearance._dispatch(make_request(receive), "POST"))
    assert response.status_code == 403 and delivered and mounted.e.records() == []


def test_slow_stream_times_out_without_engine_dispatch(mounted, monkeypatch):
    from arkheia_clearance import ingress
    monkeypatch.setattr(ingress, "BODY_TIMEOUT_SECONDS", 0.01)
    async def receive():
        await asyncio.sleep(0.05)
        return {"type": "http.request", "body": b"{}", "more_body": False}
    response = asyncio.run(clearance._dispatch(make_request(receive), "POST"))
    assert response.status_code == 408 and mounted.e.records() == []
    assert clearance.admission.acquire() is None
    clearance.admission.release()


def test_busy_gate_is_nonqueued_and_never_receives(mounted, monkeypatch):
    gate = Admission(concurrency=1)
    monkeypatch.setattr(clearance, "admission", gate)
    assert gate.acquire() is None
    async def receive():
        raise AssertionError("busy request must not read")
    try:
        response = asyncio.run(clearance._dispatch(make_request(receive), "POST"))
        assert response.status_code == 503 and mounted.e.records() == []
    finally:
        gate.release()


def test_malformed_content_length_and_duplicate_headers_do_not_read(mounted):
    async def receive():
        raise AssertionError("malformed request must not read")
    for headers in ([(b"content-length", b"-1")], [(b"content-length", b"1"), (b"content-length", b"1")]):
        response = asyncio.run(clearance._dispatch(make_request(receive, headers), "POST"))
        assert response.status_code == 400


def test_authenticated_root_quota_is_bounded_before_authority_commit(h):
    service = ClearanceService(h.e, 0)
    service.ingress._quotas[h.w.issuer.public_hex] = Admission(capacity=2, refill_per_second=1, concurrency=1, clock=lambda: 0)
    for i in range(2):
        actor = h.w.agent(f"quota-legitimate-{i}")
        obj = h.w.mandate(actor, h.w.lease(actor, issued=0), t=h.e.clock + 1, tag=f"quota-{i}")
        assert send(service, obj)[0] == 200
    before = h.e.head_snapshot()
    actor = h.w.agent("quota-over-limit")
    obj = h.w.mandate(actor, h.w.lease(actor, issued=0), t=h.e.clock + 1, tag="quota-over-limit")
    status, _, body = send(service, obj)
    assert status == 429 and json.loads(body)["receipt_hash"] is None
    assert h.e.head_snapshot() == before and len(h.e.records()) == 2
