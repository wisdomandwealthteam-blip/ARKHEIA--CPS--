from __future__ import annotations

import hashlib
import json

import pytest
from fastapi.testclient import TestClient

from arkheia_receipt import Keyring, canonical_bytes, signing_key_from_seed_hex, verify_receipt
from cps_backend.main import app
from cps_backend.services import harmony
from cps_backend.services.receipt_gateway import load_keyring

client = TestClient(app)
SEED = "42" * 32


@pytest.fixture
def signer(monkeypatch):
    monkeypatch.setenv("HARMONY_SIGNING_SEED_HEX", SEED)
    monkeypatch.setenv("HARMONY_ENGINE_COMMIT_SHA", "a" * 40)
    key = signing_key_from_seed_hex(SEED)
    return Keyring({"keys": [{
        "algorithm": "Ed25519", "public_key_id": key.public_key_id,
        "public_key_hex": key.public_key_hex, "status": "active",
    }]})


def test_verify_canonical_sorting_and_signed_receipts(signer):
    baseline = {"z": [1, {"b": "é", "a": 2}], "score_bps": 10000}
    candidate = {"score_bps": 10000, "z": [1, {"a": 2, "b": "é"}]}
    response = client.post("/api/harmony/verify", json={"candidate": candidate, "baseline": baseline})
    result = response.json()
    assert response.status_code == 200 and result["status"] == "PASS"
    assert canonical_bytes(baseline) == '{"score_bps":10000,"z":[1,{"a":2,"b":"é"}]}'.encode()
    assert result["baseline_sha256"] == hashlib.sha256(canonical_bytes(baseline)).hexdigest()
    assert result["check_id"].startswith("chk_") and result["harmony_id"].startswith("hrm_")
    receipt = result["receipt"]
    assert receipt["schema_version"] == "1.0.0"
    assert verify_receipt(receipt, signer)["valid"]
    receipt["verdict_payload"]["verdict"] = "TAMPERED"
    assert not verify_receipt(receipt, signer)["valid"]


def test_verify_drift_and_vault_seal(signer):
    response = client.post("/api/harmony/verify", json={"baseline": {"a": 1}, "candidate": {"a": 2}})
    assert response.json()["status"] == "HOLD"
    assert verify_receipt(response.json()["receipt"], signer)["valid"]
    content = {"lyrics": "A draft", "version": 1}
    digest = hashlib.sha256(canonical_bytes(content)).hexdigest()
    result = client.post("/api/harmony/vault/seal", json={"content": content, "baseline_sha256": digest}).json()
    assert result["status"] == "PASS" and not result["drift"]
    assert result["provenance_id"].startswith("prv_") and result["content_sha256"] == digest
    assert verify_receipt(result["receipt"], signer)["valid"]
    drift = client.post("/api/harmony/vault/seal", json={"content": content, "baseline_sha256": "0" * 64}).json()
    assert drift["status"] == "HOLD" and drift["drift"]
    assert verify_receipt(drift["receipt"], signer)["valid"]


@pytest.mark.parametrize("body", [
    b'{"baseline":{"a":1.0},"candidate":{"a":1}}',
    b'{"baseline":{"a":1e0},"candidate":{"a":1}}',
    b'{"baseline":{"a":1,"a":2},"candidate":{}}',
    b'{"baseline":{"score_bps":10001},"candidate":{}}',
    b'{"baseline":{"score":true},"candidate":{}}',
    b'{"baseline":"\\ud800","candidate":{}}',
])
def test_invalid_payloads_fail_closed(signer, body):
    response = client.post("/api/harmony/verify", content=body, headers={"content-type": "application/json"})
    assert response.status_code == 422 and response.json()["status"] == "HOLD"
    assert "receipt" not in response.json()


@pytest.mark.parametrize("content, finding", [
    ("sk_live_example", "API_KEY"),
    ("sk_test_example", "API_KEY"),
    ("whsec_example", "API_KEY"),
    ("ghp_example", "API_KEY"),
    ("AKIAexample", "API_KEY"),
    ("-----BEGIN RSA PRIVATE KEY-----", "PRIVATE_KEY"),
    ("someone@example.com", "EMAIL"),
    ("123-45-6789", "SSN"),
    ("212-555-0100", "PHONE"),
    ("http://localhost:8000/test", "LOCALHOST"),
    ('fetch("http://localhost")', "LOCALHOST"),
    ("fetch('HTTP://LOCALHOST/path')", "LOCALHOST"),
])
def test_scratchpad_blocks_leaks_without_echoing_content(content, finding):
    response = client.post("/api/harmony/scratchpad/screen", json={"content": content})
    result = response.json()
    assert result["status"] == "HOLD" and result["promotion_allowed"] is False
    assert result["governance_id"].startswith("gov_") and finding in result["findings"]
    assert content not in response.text


def test_scratchpad_clean():
    result = client.post("/api/harmony/scratchpad/screen", json={"content": "A safe draft"}).json()
    assert result["status"] == "PASS" and result["promotion_allowed"] is True
    assert result["findings"] == []


def test_scratchpad_does_not_confuse_other_hosts_with_localhost():
    result = client.post("/api/harmony/scratchpad/screen", json={
        "content": 'fetch("http://localhost.example.com")',
    }).json()
    assert result["status"] == "PASS"


def test_unavailable_signer_and_unsigned_receipt_fail_closed(monkeypatch, signer):
    monkeypatch.delenv("HARMONY_SIGNING_SEED_HEX")
    response = client.post("/api/harmony/verify", json={"baseline": {}, "candidate": {}})
    assert response.status_code == 502 and response.json()["status"] == "HOLD"
    monkeypatch.setenv("HARMONY_SIGNING_SEED_HEX", SEED)
    receipt = client.post("/api/harmony/verify", json={"baseline": {}, "candidate": {}}).json()["receipt"]
    del receipt["signature"]
    assert not verify_receipt(receipt, signer)["valid"]


def test_missing_generated_signature_is_not_returned(monkeypatch, signer):
    original = harmony.sign_receipt

    def unsigned(*args, **kwargs):
        receipt = original(*args, **kwargs)
        del receipt["signature"]
        return receipt

    monkeypatch.setattr(harmony, "sign_receipt", unsigned)
    response = client.post("/api/harmony/verify", json={"baseline": {}, "candidate": {}})
    assert response.status_code == 502 and response.json() == {
        "status": "HOLD", "error": "signer_unavailable",
    }


def test_vault_rejects_float_and_bad_baseline(signer):
    for payload in [
        {"content": {"score": 0.5}, "baseline_sha256": "0" * 64},
        {"content": "draft", "baseline_sha256": "invalid"},
    ]:
        response = client.post("/api/harmony/vault/seal", json=payload)
        assert response.status_code == 422 and response.json()["status"] == "HOLD"


def test_vault_cannot_bypass_screening(signer):
    content = {"draft": ["Use sk_live_example", "architecture"]}
    digest = hashlib.sha256(canonical_bytes(content)).hexdigest()
    result = client.post("/api/harmony/vault/seal", json={
        "content": content, "baseline_sha256": digest,
    }).json()
    assert result["status"] == "HOLD" and not result["drift"]
    assert result["findings"] == ["API_KEY"]
    assert result["receipt"]["verdict_payload"]["verdict"] == "UNVERIFIED"
    assert verify_receipt(result["receipt"], signer)["valid"]


def test_harmony_key_does_not_disable_verify_only_gateway(monkeypatch, tmp_path, signer):
    monkeypatch.delenv("ARKHEIA_SIGNING_SEED_HEX", raising=False)
    keyring_path = tmp_path / "keys.json"
    keyring_path.write_text(json.dumps(signer.to_json()))
    monkeypatch.setenv("ARKHEIA_TRUSTED_KEYS_FILE", str(keyring_path))
    assert load_keyring().to_json() == signer.to_json()
