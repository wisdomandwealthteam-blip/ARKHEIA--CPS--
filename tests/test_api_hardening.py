"""Production-edge tests for the protected HTTP assessment boundary."""
from copy import deepcopy
import hashlib
import json
from types import SimpleNamespace

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from cps_backend.routers import emergence as protected
from cps_backend.services import rate_limit
from emergence.api.audit import rounded_number, rounded_probabilities

PRO_HEADERS = {"X-API-Key": "test-pro-key"}


def canonical(value):
    # Independent client implementation of the documented receipt protocol.
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode("utf-8")


def verify_receipt(request, response):
    body = response.json()
    receipt = body.pop("receipt")
    normalized = {
        **request,
        "target_regime_for_governance": request.get("target_regime_for_governance"),
        "custom_regime_library": request.get("custom_regime_library"),
        "bootstrap_samples": request.get("bootstrap_samples", 300),
    }
    input_digest = hashlib.sha256(canonical(normalized)).hexdigest()
    output_digest = hashlib.sha256(canonical(body)).hexdigest()
    assert receipt["input_sha256"] == input_digest
    assert receipt["output_sha256"] == output_digest
    assert receipt["algorithm"] == "sha256"
    assert receipt["canonicalization"] == "emergence-json-v1"
    assert receipt["assessment_version"] == "0.2.0"
    assert receipt["assessment_id"] == hashlib.sha256(
        f"emergence:0.2.0:{input_digest}:{output_digest}".encode("utf-8")
    ).hexdigest()
    return receipt


def test_pro_response_has_independently_verifiable_deterministic_digests(client, telemetry_payload):
    responses = [client.post("/emergence/assess", headers=PRO_HEADERS,
                             json=telemetry_payload) for _ in range(2)]
    assert all(response.status_code == 200 for response in responses)
    assert responses[0].content == responses[1].content
    assert verify_receipt(telemetry_payload, responses[0]) == verify_receipt(telemetry_payload, responses[1])


def test_receipt_ignores_json_key_order_and_normalizes_defaults(client, telemetry_payload):
    original = client.post("/emergence/assess", headers=PRO_HEADERS, json=telemetry_payload)
    reordered = json.loads(json.dumps(telemetry_payload, sort_keys=True))
    reordered.update(bootstrap_samples=300, target_regime_for_governance=None,
                     custom_regime_library=None)
    second = client.post("/emergence/assess", headers=PRO_HEADERS, json=reordered)
    assert original.status_code == second.status_code == 200
    assert original.content == second.content
    verify_receipt(reordered, second)


def test_changed_input_changes_receipt_and_output_digest(client, telemetry_payload):
    original = client.post("/emergence/assess", headers=PRO_HEADERS, json=telemetry_payload)
    changed = deepcopy(telemetry_payload)
    changed["telemetry"]["transition_counts"]["active"]["success"] = 4
    second = client.post("/emergence/assess", headers=PRO_HEADERS, json=changed)
    assert original.status_code == second.status_code == 200
    first_receipt, second_receipt = verify_receipt(telemetry_payload, original), verify_receipt(changed, second)
    assert first_receipt["input_sha256"] != second_receipt["input_sha256"]
    assert first_receipt["output_sha256"] != second_receipt["output_sha256"]
    assert first_receipt["assessment_id"] != second_receipt["assessment_id"]


def test_router_dependency_is_inherited_by_future_emergence_routes(client):
    assert protected.router.dependencies[0].dependency is protected.require_emergence_access
    probe = APIRouter(prefix="/emergence")

    @probe.get("/audit-probe")
    def audit_probe():
        return {"ok": True}

    # Include the same dependency objects on a fresh router, leaving production
    # app routes unmodified. FastAPI propagates these to every included route.
    wrapper = APIRouter(dependencies=protected.router.dependencies)
    wrapper.include_router(probe)
    app = FastAPI()
    app.include_router(wrapper)
    with TestClient(app) as local:
        assert local.get("/emergence/audit-probe").status_code == 401
        assert local.get("/emergence/audit-probe", headers={"X-API-Key": "invalid"}).status_code == 401
        assert local.get("/emergence/audit-probe", headers={"X-API-Key": "test-free-key"}).status_code == 403
        assert local.get("/emergence/audit-probe", headers=PRO_HEADERS).status_code == 200


def test_pro_limit_allows_300_then_returns_429_and_expires(client, telemetry_payload, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(rate_limit, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    for _ in range(300):
        response = client.post("/emergence/assess", headers=PRO_HEADERS, json=telemetry_payload)
        assert response.status_code == 200, response.text
    blocked = client.post("/emergence/assess", headers=PRO_HEADERS, json=telemetry_payload)
    assert blocked.status_code == 429
    assert "300 requests/minute" in blocked.json()["detail"]
    assert blocked.headers["Retry-After"] == "60"
    assert len(rate_limit._request_log["tenant:test-pro-key"]) == 300
    # Another tenant is not charged against the Pro tenant's quota.
    assert client.post("/emergence/assess", headers={"X-API-Key": "test-enterprise-key"},
                       json=telemetry_payload).status_code == 200
    clock[0] += 60.0
    assert client.post("/emergence/assess", headers=PRO_HEADERS,
                       json=telemetry_payload).status_code == 200


def test_forbidden_and_unauthenticated_requests_do_not_consume_quota(client, telemetry_payload):
    for headers in ({}, {"X-API-Key": "invalid"}, {"X-API-Key": "test-free-key"}):
        assert client.post("/emergence/assess", headers=headers,
                           json=telemetry_payload).status_code in (401, 403)
    assert not rate_limit._request_log


@pytest.mark.parametrize("location", ["request", "telemetry", "state", "custom-regime"])
def test_unknown_request_fields_return_structured_422(client, telemetry_payload, location):
    payload = deepcopy(telemetry_payload)
    target = payload
    if location == "telemetry":
        target = payload["telemetry"]
    elif location == "state":
        target = payload["telemetry"]["states"][0]
    elif location == "custom-regime":
        payload["custom_regime_library"] = [{
            "name": "test", "forward_rate": 0.0, "backward_rate": 0.0,
            "terminal_rate_a": 0.3, "terminal_rate_b": 0.2,
        }]
        target = payload["custom_regime_library"][0]
    target["unexpected"] = "must-not-be-ignored"
    response = client.post("/emergence/assess", headers=PRO_HEADERS, json=payload)
    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "invalid_assessment_request"
    assert any(error["type"] == "extra_forbidden" for error in detail["errors"])


@pytest.mark.parametrize("count", [-1, 1.5, True, "3"])
def test_counts_must_be_nonnegative_strict_integers(client, telemetry_payload, count):
    telemetry_payload["telemetry"]["transition_counts"]["active"]["success"] = count
    response = client.post("/emergence/assess", headers=PRO_HEADERS, json=telemetry_payload)
    assert response.status_code == 422, response.text
    assert response.json()["detail"]["errors"]


@pytest.mark.parametrize("case", ["duplicates", "unknown-start", "unknown-source", "unknown-target",
                                  "no-absorbing", "all-absorbing", "absorbing-start", "absorbing-exit",
                                  "too-many-states", "empty-name"])
def test_invalid_telemetry_structure_is_422_never_500(client, telemetry_payload, case):
    telemetry = telemetry_payload["telemetry"]
    if case == "duplicates":
        telemetry["states"][1]["name"] = "active"
    elif case == "unknown-start":
        telemetry["start_state"] = "unknown"
    elif case == "unknown-source":
        telemetry["transition_counts"]["unknown"] = {"active": 1}
    elif case == "unknown-target":
        telemetry["transition_counts"]["active"]["unknown"] = 1
    elif case == "no-absorbing":
        for state in telemetry["states"]:
            state["is_absorbing"] = False
    elif case == "all-absorbing":
        telemetry["states"][0]["is_absorbing"] = True
    elif case == "absorbing-start":
        telemetry["start_state"] = "success"
    elif case == "absorbing-exit":
        telemetry["transition_counts"]["success"] = {"active": 1}
    elif case == "too-many-states":
        telemetry["states"].extend({"name": f"extra-{i}", "is_absorbing": False} for i in range(126))
    elif case == "empty-name":
        telemetry["states"][0]["name"] = ""
    response = client.post("/emergence/assess", headers=PRO_HEADERS, json=telemetry_payload)
    assert response.status_code == 422, response.text
    assert response.json()["detail"]["code"] == "invalid_assessment_request"


@pytest.mark.parametrize("case", ["self-loop", "missing-counts", "closed-cycle", "near-singular-scalar", "ill-conditioned"])
def test_nonabsorbing_or_unstable_matrix_is_structured_400_never_500(client, telemetry_payload, case):
    telemetry = telemetry_payload["telemetry"]
    if case == "self-loop":
        telemetry["transition_counts"] = {"active": {"active": 10}}
    elif case == "missing-counts":
        telemetry["transition_counts"] = {}
    elif case == "closed-cycle":
        telemetry["states"][1]["is_absorbing"] = False
        telemetry["transition_counts"] = {"active": {"success": 1}, "success": {"active": 1}}
    elif case == "near-singular-scalar":
        telemetry["transition_counts"] = {"active": {"active": 10**15, "success": 1}}
    elif case == "ill-conditioned":
        telemetry["states"][1]["is_absorbing"] = False
        telemetry["transition_counts"] = {
            "active": {"active": 10**15, "failure": 1},
            "success": {"failure": 1},
        }
    response = client.post("/emergence/assess", headers=PRO_HEADERS, json=telemetry_payload)
    assert response.status_code == 400, response.text
    detail = response.json()["detail"]
    assert isinstance(detail, dict)
    assert detail["code"] and detail["message"]
    assert "receipt" not in response.json()


def test_three_absorbing_probabilities_round_to_a_complete_distribution(client):
    payload = {"telemetry": {
        "states": [{"name": "active", "is_absorbing": False}] +
                  [{"name": name, "is_absorbing": True} for name in ("a", "b", "c")],
        "transition_counts": {"active": {"a": 1, "b": 1, "c": 1}},
        "start_state": "active",
    }}
    response = client.post("/emergence/assess", headers=PRO_HEADERS, json=payload)
    assert response.status_code == 200, response.text
    probabilities = response.json()["prediction"]["regime_probabilities"]
    assert probabilities == {"a": 0.3334, "b": 0.3333, "c": 0.3333}
    assert sum(round(value * 10000) for value in probabilities.values()) == 10000
    verify_receipt(payload, response)


def test_rounding_is_finite_and_removes_negative_zero():
    assert str(rounded_number(-0.000001, 4)) == "0.0"
    assert rounded_number(0.12345, 4) == 0.1234
    for invalid in (float("nan"), float("inf")):
        with pytest.raises(ValueError):
            rounded_number(invalid, 4)
    with pytest.raises(ValueError):
        rounded_probabilities({"a": -0.1, "b": 1.1})
    with pytest.raises(ValueError):
        rounded_probabilities({"a": 0.5})


def test_emergence_and_risk_share_the_same_tenant_quota(client, telemetry_payload, monkeypatch):
    monkeypatch.setattr(rate_limit, "time", SimpleNamespace(monotonic=lambda: 1000.0))
    rate_limit._request_log["tenant:test-pro-key"].extend([1000.0] * 299)
    risk = client.post("/risk/auto", headers=PRO_HEADERS,
                       json={"vin": "test-vin", "driver_age": 35, "vehicle_value": 20000})
    assert risk.status_code == 200, risk.text
    assert client.post("/emergence/assess", headers=PRO_HEADERS,
                       json=telemetry_payload).status_code == 429


def test_numerical_solver_failure_is_structured_400(client, telemetry_payload, monkeypatch):
    import numpy as np

    def fail(*args, **kwargs):
        raise np.linalg.LinAlgError("Synthetic solver failure")

    monkeypatch.setattr(np.linalg, "solve", fail)
    response = client.post("/emergence/assess", headers=PRO_HEADERS, json=telemetry_payload)
    assert response.status_code == 400, response.text
    assert response.json()["detail"]["code"] == "linear_algebra_failure"


def test_nonfinite_custom_reference_is_structured_422(client, telemetry_payload):
    telemetry_payload["custom_regime_library"] = [{
        "name": "bad", "forward_rate": float("nan"), "backward_rate": 0.0,
        "terminal_rate_a": 0.3, "terminal_rate_b": 0.2,
    }]
    response = client.post("/emergence/assess", headers={**PRO_HEADERS, "Content-Type": "application/json"},
                           content=json.dumps(telemetry_payload))
    assert response.status_code == 422, response.text
    assert response.json()["detail"]["code"] == "invalid_assessment_request"


def test_legacy_emergence_entry_point_uses_the_same_protected_app(client):
    from cps_backend.main import app as cps_app
    from emergence.main import app as legacy_app

    assert legacy_app is cps_app
