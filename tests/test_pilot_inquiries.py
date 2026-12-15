"""Anonymous intake regression tests; temporary disk only, no live providers."""
from __future__ import annotations

import asyncio
import errno
import json
import logging
import os
import subprocess
import sys
import threading
import traceback
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from arkheia_clearance.ingress import Admission
from cps_backend.config import CORS_FRONTEND_ORIGINS, DEVELOPMENT_API_KEY, Settings, settings
from cps_backend.main import _BoundedBodies, app, fastapi_app
from cps_backend.schemas.pilot import INQUIRY_PATH, MAX_BODY_BYTES, PilotInquiry
from cps_backend.services import auth, consumer_owner, durable_json, pilot_inquiry_store as store

PAYLOAD = {"name": "Pilot Person", "work_email": "pilot.person@example.test", "workflow_note": "Review an agent workflow."}
SECRET = "PRIVATE-INQUIRY-DETAIL"


@pytest.fixture
def client(tmp_path, monkeypatch):
    values = {"pilot_inquiry_store_path": str(tmp_path / "pilot.json"), "environment": "development",
              "require_auth": False, "valid_api_keys": [DEVELOPMENT_API_KEY]}
    old = {key: getattr(settings, key) for key in values}
    for key, value in values.items():
        object.__setattr__(settings, key, value)
    with TestClient(app, raise_server_exceptions=True) as test_client:
        test_client.get("/health")  # Build the actual middleware stack.
        stack = fastapi_app.middleware_stack
        while not isinstance(stack, _BoundedBodies):
            stack = stack.app
        monkeypatch.setattr(stack, "pilot_admission", Admission(capacity=12, refill_per_second=1, concurrency=2))
        test_client.pilot_gate = stack
        try:
            yield test_client
        finally:
            for key, value in old.items():
                object.__setattr__(settings, key, value)


def _post(client, payload=PAYLOAD, **kwargs):
    return client.post(INQUIRY_PATH, json=payload, **kwargs)


def _rows():
    return json.loads(Path(settings.pilot_inquiry_store_path).read_text())["inquiries"]


def _assert_private(response, caplog, *secrets):
    assert response.headers["cache-control"] == "no-store"
    for secret in secrets:
        assert secret not in response.text + caplog.text


def test_success_is_exact_durable_trimmed_and_receipt_only(client, caplog):
    caplog.set_level(logging.INFO, logger="cps_backend")
    payload = {"name": "  Pilot Person  ", "work_email": "  pilot.person@example.test  ",
               "workflow_note": "  First step\r\nSecond step\n  "}
    response = _post(client, payload)
    assert response.status_code == 201
    receipt = response.json()
    assert set(receipt) == {"status", "inquiry_id"} and receipt["status"] == "received"
    assert len(receipt["inquiry_id"]) == 36 and receipt["inquiry_id"].startswith("inq_")
    assert all(char in "0123456789abcdef" for char in receipt["inquiry_id"][4:])
    rows = _rows()
    assert set(rows) == {receipt["inquiry_id"]}
    row = rows[receipt["inquiry_id"]]
    assert set(row) == {"name", "work_email", "workflow_note", "received_at", "inquiry_id"}
    assert row["name"] == "Pilot Person" and row["work_email"] == "pilot.person@example.test"
    assert row["workflow_note"] == "First step\r\nSecond step"
    stamp = datetime.fromisoformat(row["received_at"])
    assert stamp.utcoffset() == timezone.utc.utcoffset(stamp)
    path = Path(settings.pilot_inquiry_store_path)
    assert path.stat().st_mode & 0o777 == 0o600
    assert Path(str(path) + ".lock").stat().st_mode & 0o777 == 0o600
    assert receipt["inquiry_id"] in caplog.text and "status=received" in caplog.text
    _assert_private(response, caplog, "Pilot Person", "pilot.person@example.test", "First step", "Second step")
    assert response.headers["x-robots-tag"] == "noindex, nofollow"


def test_repeated_submissions_get_new_ids_and_preserve_records(client):
    first = _post(client).json()["inquiry_id"]
    second = _post(client, {**PAYLOAD, "name": "Other Person"}).json()["inquiry_id"]
    assert first != second and len(_rows()) == 2
    assert _rows()[first]["name"] == PAYLOAD["name"]


@pytest.mark.parametrize("field", ["name", "work_email", "workflow_note"])
@pytest.mark.parametrize("value", [None, True, 0, 1.2, [], {}, [SECRET], "", "   ", "\u00a0"])
def test_required_strict_nonempty_fields(client, field, value, caplog):
    response = _post(client, {**PAYLOAD, field: value})
    assert response.status_code == 422
    _assert_private(response, caplog, SECRET, PAYLOAD["work_email"], PAYLOAD["name"])
    assert not Path(settings.pilot_inquiry_store_path).exists()


@pytest.mark.parametrize("field", ["name", "work_email", "workflow_note"])
def test_missing_field_rejected(client, field):
    response = _post(client, {key: value for key, value in PAYLOAD.items() if key != field})
    assert response.status_code == 422
    assert not Path(settings.pilot_inquiry_store_path).exists()


@pytest.mark.parametrize("payload", [None, [], "PRIVATE-INQUIRY-DETAIL", 123, {}, {**PAYLOAD, SECRET: {"secret": SECRET}},
                                      {**PAYLOAD, "api_key": SECRET}, {**PAYLOAD, "phone": SECRET}])
def test_nonobject_and_extra_fields_rejected_without_echo(client, payload, caplog):
    response = client.post(INQUIRY_PATH, content=json.dumps(payload), headers={"Content-Type": "application/json"})
    assert response.status_code == 422
    _assert_private(response, caplog, SECRET)
    assert not Path(settings.pilot_inquiry_store_path).exists()


@pytest.mark.parametrize("field,limit", [("name", 100), ("workflow_note", 1000)])
def test_exact_limits_accepted_after_trim_and_over_limit_rejected(client, field, limit):
    assert _post(client, {**PAYLOAD, field: "  " + "é" * limit + "  "}).status_code == 201
    assert _post(client, {**PAYLOAD, field: "é" * (limit + 1)}).status_code == 422
    assert len(_rows()) == 1


def test_email_exact_254_character_limit(client):
    email = "a" * 64 + "@" + ".".join(["b" * 63, "c" * 63, "d" * 56, "test"])
    assert len(email) == 254
    assert _post(client, {**PAYLOAD, "work_email": email}).status_code == 201
    assert _post(client, {**PAYLOAD, "work_email": email.replace("d" * 56, "d" * 57)}).status_code == 422


@pytest.mark.parametrize("email", ["not-an-email-private", "a@", "@example.test", "a@@example.test", "a b@example.test",
    ".a@example.test", "a.@example.test", "a..b@example.test", "a@localhost", "a@.example.test", "a@example..test",
    "a@-example.test", "a@example-.test", "a@exam_ple.test", "a@example.123", "a@example.test.",
    "a" * 65 + "@example.test", "a@" + "b" * 64 + ".test", "Name <a@example.test>", "ä@example.test"])
def test_malformed_email_rejected(client, email, caplog):
    response = _post(client, {**PAYLOAD, "work_email": email})
    assert response.status_code == 422
    _assert_private(response, caplog, email)


@pytest.mark.parametrize("field", ["name", "work_email", "workflow_note"])
@pytest.mark.parametrize("digits", ["123456789012", "4111 1111 1111 1111", "123-456-789-012", "123.456.789.012",
    "123/456/789/012", "(123) 456 789 012", "١٢٣٤٥٦٧٨٩٠١٢", "123\u2011456\u2011789\u2011012"])
def test_account_card_patterns_rejected_in_every_field(client, field, digits, caplog):
    value = digits + "@example.test" if field == "work_email" else digits
    response = _post(client, {**PAYLOAD, field: value})
    assert response.status_code == 422
    _assert_private(response, caplog, digits)
    assert not Path(settings.pilot_inquiry_store_path).exists()


@pytest.mark.parametrize("char", ["\x00", "\x01", "\x1b", "\x7f", "\x85", "\t", "\u200b", "\u202e", "\u2028", "\u2029", "\ud800"])
@pytest.mark.parametrize("field", ["name", "work_email", "workflow_note"])
def test_unsafe_controls_rejected_even_at_trim_edges(client, field, char, caplog):
    # Explicit JSON escapes also exercise unpaired surrogate rejection safely.
    payload = {**PAYLOAD, field: char + PAYLOAD[field]}
    response = client.post(INQUIRY_PATH, content=json.dumps(payload), headers={"Content-Type": "application/json"})
    assert response.status_code == 422
    _assert_private(response, caplog, PAYLOAD["work_email"])


@pytest.mark.parametrize("field", ["name", "work_email"])
def test_newline_not_allowed_in_single_line_fields(client, field):
    assert _post(client, {**PAYLOAD, field: "\n" + PAYLOAD[field]}).status_code == 422


def test_bare_carriage_return_rejected_but_normal_notes_and_short_numbers_allowed(client):
    assert _post(client, {**PAYLOAD, "workflow_note": "Line one\rLine two"}).status_code == 422
    assert _post(client, {**PAYLOAD, "workflow_note": "Release 2026-12-14\nReference 12345678901"}).status_code == 201


@pytest.mark.parametrize("content", [b"", b"null", b"[]", b'{"name":"PRIVATE-INQUIRY-DETAIL"', b"\xff",
    b'{"name":"a","name":"b","work_email":"a@example.test","workflow_note":"note"}',
    b'{"name":NaN,"work_email":"a@example.test","workflow_note":"note"}',
    b'{"name":Infinity,"work_email":"a@example.test","workflow_note":"note"}'])
def test_malformed_or_nonstandard_json_is_private(client, content, caplog):
    response = client.post(INQUIRY_PATH, content=content, headers={"Content-Type": "application/json"})
    assert response.status_code in {400, 422}
    _assert_private(response, caplog, SECRET)
    assert not Path(settings.pilot_inquiry_store_path).exists()


@pytest.mark.parametrize("content_type", [None, "text/plain", "application/x-www-form-urlencoded", "application/problem+json"])
def test_json_content_type_required(client, content_type):
    headers = {} if content_type is None else {"Content-Type": content_type}
    response = client.post(INQUIRY_PATH, content=json.dumps(PAYLOAD), headers=headers)
    assert response.status_code == 415 and response.headers["cache-control"] == "no-store"


def test_json_charset_and_duplicate_content_type(client):
    assert client.post(INQUIRY_PATH, content=json.dumps(PAYLOAD), headers={"Content-Type": "application/json; charset=utf-8"}).status_code == 201
    response = client.post(INQUIRY_PATH, content=json.dumps(PAYLOAD), headers=[
        ("Content-Type", "application/json"), ("Content-Type", "text/plain")])
    assert response.status_code == 415


@pytest.mark.parametrize("origin", CORS_FRONTEND_ORIGINS)
def test_public_preflight_needs_only_content_type(client, origin):
    response = client.options(INQUIRY_PATH, headers={"Origin": origin, "Access-Control-Request-Method": "POST",
                                                   "Access-Control-Request-Headers": "content-type"})
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == origin
    assert "POST" in response.headers["access-control-allow-methods"]
    response = _post(client, headers={"Origin": origin})
    assert response.status_code == 201 and response.headers["access-control-allow-origin"] == origin


def test_disallowed_origin_preflight_denied(client):
    response = client.options(INQUIRY_PATH, headers={"Origin": "https://untrusted.example", "Access-Control-Request-Method": "POST"})
    assert response.status_code == 400 and "access-control-allow-origin" not in response.headers


def test_production_anonymous_boundary_does_not_weaken_other_auth(client, monkeypatch, caplog):
    object.__setattr__(settings, "environment", "production")
    object.__setattr__(settings, "require_auth", True)
    object.__setattr__(settings, "valid_api_keys", [])
    def fail(*args, **kwargs):
        raise AssertionError("Inquiry must never resolve enterprise or owner auth")
    monkeypatch.setattr(auth, "effective_tier", fail)
    monkeypatch.setattr(consumer_owner, "require_owner", fail)
    for headers in ({}, {"X-API-Key": SECRET}, {"Authorization": "Bearer " + SECRET}):
        assert _post(client, headers=headers).status_code == 201
    assert client.get("/billing/status").status_code == 401
    assert client.get("/api/clearcheck/orders").status_code == 401
    assert len(_rows()) == 3 and SECRET not in Path(settings.pilot_inquiry_store_path).read_text() + caplog.text


def test_openapi_public_contract_and_no_read_endpoint(client):
    operation = app.openapi()["paths"][INQUIRY_PATH]["post"]
    assert not operation.get("security")
    schema = operation["requestBody"]["content"]["application/json"]["schema"]
    assert set(schema["required"]) == set(PAYLOAD) and schema["additionalProperties"] is False
    assert set(schema["properties"]) == set(PAYLOAD)
    assert client.get(INQUIRY_PATH).status_code == 405
    assert client.get(INQUIRY_PATH + "/inq_" + "a" * 32).status_code == 404
    assert client.get("/data/pilot_inquiries.json").status_code == 404


@pytest.mark.parametrize("stage", ["dump", "file_fsync", "replace", "directory_fsync"])
def test_every_commit_failure_is_503_private_and_retryable(client, monkeypatch, caplog, stage):
    assert _post(client).status_code == 201
    path = Path(settings.pilot_inquiry_store_path)
    before = path.read_bytes()
    fsync = durable_json.os.fsync
    calls = 0
    def fail(*args, **kwargs):
        raise OSError(errno.ENOSPC, SECRET)
    def fault_fsync(fd):
        nonlocal calls
        calls += 1
        if calls == (1 if stage == "file_fsync" else 2):
            fail()
        return fsync(fd)
    with monkeypatch.context() as m:
        if stage == "dump":
            m.setattr(durable_json.json, "dump", fail)
        elif stage == "replace":
            m.setattr(durable_json.os, "replace", fail)
        else:
            m.setattr(durable_json.os, "fsync", fault_fsync)
        response = _post(client, headers={"Origin": "https://ericscott.ai"})
        assert response.status_code == 503 and response.headers["retry-after"] == "1"
        assert "inquiry_id" not in response.json() and response.headers["access-control-allow-origin"] == "https://ericscott.ai"
        _assert_private(response, caplog, SECRET, PAYLOAD["work_email"], PAYLOAD["name"])
    if stage != "directory_fsync":
        assert path.read_bytes() == before
    else:
        assert len(_rows()) == 2  # Replace completed, durability acknowledgement failed.
    assert _post(client).status_code == 201
    assert len(_rows()) == (3 if stage == "directory_fsync" else 2)
    assert not list(path.parent.glob(".payment-store-*"))


@pytest.mark.parametrize("error_class", [OSError, RuntimeError, store.PilotInquiryStoreError])
def test_unexpected_storage_exceptions_are_also_private_503(client, monkeypatch, caplog, error_class):
    def fail(*args):
        raise error_class(SECRET + PAYLOAD["work_email"])
    monkeypatch.setattr(store, "record_inquiry", fail)
    response = _post(client)
    assert response.status_code == 503 and response.headers["retry-after"] == "1"
    _assert_private(response, caplog, SECRET, PAYLOAD["work_email"])
    assert all(record.exc_info is None for record in caplog.records if record.name == "cps_backend")


@pytest.mark.parametrize("content", [b'{PRIVATE-INQUIRY-DETAIL', b'\xffPRIVATE-INQUIRY-DETAIL', b'null', b'[]', b'{}',
    b'{"schema_version":1,"inquiries":{},"extra":"PRIVATE-INQUIRY-DETAIL"}',
    b'{"schema_version":1,"schema_version":1,"inquiries":{}}',
    b'{"schema_version":true,"inquiries":{}}', b'{"schema_version":1,"inquiries":{"bad":{}}}',
    b'{"schema_version":1,"inquiries":NaN}'])
def test_corruption_never_reset_overwritten_or_exposed(client, content, caplog):
    path = Path(settings.pilot_inquiry_store_path)
    path.write_bytes(content)
    response = _post(client)
    assert response.status_code == 503 and path.read_bytes() == content
    _assert_private(response, caplog, SECRET)
    with pytest.raises(store.PilotInquiryStoreError) as error:
        store.record_inquiry(PilotInquiry(**PAYLOAD))
    assert error.value.__context__ is None
    assert SECRET not in "".join(traceback.format_exception(error.value))


@pytest.mark.parametrize("mutation", ["id", "extra", "email", "timestamp", "untrimmed", "missing"])
def test_existing_row_validation_fails_closed(client, mutation):
    assert _post(client).status_code == 201
    path = Path(settings.pilot_inquiry_store_path)
    data = json.loads(path.read_text())
    row = next(iter(data["inquiries"].values()))
    if mutation == "id":
        row["inquiry_id"] = "inq_" + "f" * 32
    elif mutation == "extra":
        row["secret"] = SECRET
    elif mutation == "email":
        row["work_email"] = "not-an-email"
    elif mutation == "timestamp":
        row["received_at"] = "2026-12-14T12:00:00"
    elif mutation == "untrimmed":
        row["name"] = " untrimmed "
    else:
        del row["workflow_note"]
    path.write_text(json.dumps(data))
    before = path.read_bytes()
    assert _post(client).status_code == 503 and path.read_bytes() == before


def test_store_capacity_is_bounded_without_deleting_received_records(client, monkeypatch):
    assert _post(client).status_code == 201
    path = Path(settings.pilot_inquiry_store_path)
    before = path.read_bytes()
    monkeypatch.setattr(store, "MAX_INQUIRIES", 1)
    assert _post(client).status_code == 503 and path.read_bytes() == before
    monkeypatch.setattr(store, "MAX_INQUIRIES", 10_000)
    monkeypatch.setattr(store, "MAX_STORE_BYTES", len(before) - 1)
    assert _post(client).status_code == 503 and path.read_bytes() == before


def test_store_new_commit_size_bound_never_acknowledges_overflow(client, monkeypatch):
    monkeypatch.setattr(store, "MAX_STORE_BYTES", 100)
    assert _post(client).status_code == 503
    assert not Path(settings.pilot_inquiry_store_path).exists()


def test_store_is_readable_and_preserved_across_new_process(client):
    assert _post(client).status_code == 201
    before = Path(settings.pilot_inquiry_store_path).read_bytes()
    script = "from cps_backend.services import pilot_inquiry_store as s; from cps_backend.config import settings; assert len(s._read(settings.pilot_inquiry_store_path)['inquiries']) == 1"
    env = {**os.environ, "CPS_PILOT_INQUIRY_STORE_PATH": settings.pilot_inquiry_store_path}
    result = subprocess.run([sys.executable, "-c", script], env=env, capture_output=True)
    assert result.returncode == 0, result.stderr.decode()
    assert Path(settings.pilot_inquiry_store_path).read_bytes() == before


def test_store_threaded_commits_do_not_lose_records(client):
    with ThreadPoolExecutor(max_workers=4) as executor:
        ids = list(executor.map(lambda _: store.record_inquiry(PilotInquiry(**PAYLOAD)), range(8)))
    assert len(set(ids)) == len(_rows()) == 8


def test_public_quota_is_scalar_and_forwarded_headers_cannot_bypass(client):
    now = [0]
    gate = Admission(capacity=2, refill_per_second=1, concurrency=2, clock=lambda: now[0])
    client.pilot_gate.pilot_admission = gate
    for expected, ip in [(201, "1.2.3.4"), (201, "5.6.7.8"), (429, "9.10.11.12")]:
        response = _post(client, headers={"X-Forwarded-For": ip, "X-Real-IP": ip})
        assert response.status_code == expected
    assert response.headers["retry-after"] == "1" and response.headers["cache-control"] == "no-store"
    assert len(_rows()) == 2 and not any(isinstance(value, dict) for value in vars(gate).values())
    now[0] += 1_000_000_000
    assert _post(client).status_code == 201


def test_invalid_requests_consume_public_quota_before_validation(client):
    client.pilot_gate.pilot_admission = Admission(capacity=1, refill_per_second=1, concurrency=2, clock=lambda: 0)
    assert _post(client, {}).status_code == 422
    assert _post(client).status_code == 429
    assert not Path(settings.pilot_inquiry_store_path).exists()


def test_concurrent_intake_has_two_nonqueued_slots_then_recovers(client, monkeypatch):
    entered = threading.Barrier(3)
    release = threading.Event()
    original = store.record_inquiry
    def blocked(inquiry):
        entered.wait(timeout=5)
        assert release.wait(timeout=5)
        return original(inquiry)
    monkeypatch.setattr(store, "record_inquiry", blocked)
    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(_post, client) for _ in range(2)]
        try:
            entered.wait(timeout=5)
            response = _post(client)
            assert response.status_code == 503 and response.headers["retry-after"] == "1"
            assert not Path(settings.pilot_inquiry_store_path).exists()
        finally:
            release.set()
        assert [future.result(timeout=5).status_code for future in futures] == [201, 201]
    monkeypatch.setattr(store, "record_inquiry", original)
    assert _post(client).status_code == 201 and len(_rows()) == 3


@pytest.mark.parametrize("path", [INQUIRY_PATH, INQUIRY_PATH + "/"])
def test_content_length_rejected_before_any_buffering(client, path):
    response = client.post(path, content=b"{}", headers={"Content-Type": "application/json", "Content-Length": str(MAX_BODY_BYTES + 1)})
    assert response.status_code == 413 and response.headers["cache-control"] == "no-store"
    assert not Path(settings.pilot_inquiry_store_path).exists()


def test_fully_escaped_unicode_at_limits_fits_tighter_body_limit(client):
    payload = {"name": "😀" * 100, "work_email": PAYLOAD["work_email"], "workflow_note": "😀" * 1000}
    content = json.dumps(payload)
    assert len(content) < MAX_BODY_BYTES
    assert client.post(INQUIRY_PATH, content=content, headers={"Content-Type": "application/json"}).status_code == 201


@pytest.mark.parametrize("mode,expected", [("stream", 413), ("slow", 408), ("interrupted", 400), ("disconnect", 400)])
def test_pilot_transport_bound_before_dispatch_without_pii(mode, expected):
    called, output = [], []
    async def downstream(scope, receive, send):
        called.append(True)
    gate = _BoundedBodies(downstream)
    gate.TIMEOUT_SECONDS = 0.01
    scope = {"type": "http", "method": "POST", "path": INQUIRY_PATH, "headers": []}
    async def receive():
        if mode == "slow":
            await asyncio.sleep(0.05)
        if mode == "interrupted":
            raise RuntimeError(SECRET)
        if mode == "disconnect":
            return {"type": "http.disconnect"}
        return {"type": "http.request", "body": b"x" * (MAX_BODY_BYTES + 1), "more_body": True}
    async def send(message):
        output.append(message)
    asyncio.run(gate(scope, receive, send))
    assert output[0]["status"] == expected and not called
    assert SECRET.encode() not in b"".join(message.get("body", b"") for message in output)
    assert gate.pilot_admission.acquire(rate_limit=False) is None
    gate.pilot_admission.release()


def test_pilot_settings_default_and_override(monkeypatch):
    monkeypatch.delenv("CPS_PILOT_INQUIRY_STORE_PATH", raising=False)
    assert Settings().pilot_inquiry_store_path == "data/pilot_inquiries.json"
    monkeypatch.setenv("CPS_PILOT_INQUIRY_STORE_PATH", "/private/disk/inquiries.json")
    assert Settings().pilot_inquiry_store_path == "/private/disk/inquiries.json"


def test_render_disk_configuration_for_private_inquiries():
    import yaml
    deployment = yaml.safe_load((Path(__file__).resolve().parents[1] / "02_render-1.yaml").read_text())
    backend = deployment["services"][0]
    env = {row["key"]: row.get("value") for row in backend["envVars"]}
    assert env["CPS_PILOT_INQUIRY_STORE_PATH"] == backend["disk"]["mountPath"] + "/pilot_inquiries.json"
    assert "--no-access-log" in backend["startCommand"]
