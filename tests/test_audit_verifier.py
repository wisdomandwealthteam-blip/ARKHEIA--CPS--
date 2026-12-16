"""Run the shipped verifier as an external client, outside the source tree."""
import json
from pathlib import Path
import subprocess
import sys

import pytest


def run_verifier(tmp_path, request, response):
    request_path, response_path = tmp_path / "request.json", tmp_path / "response.json"
    request_path.write_text(json.dumps(request), encoding="utf-8")
    response_path.write_text(json.dumps(response), encoding="utf-8")
    script = Path(__file__).resolve().parents[1] / "scripts/verify_assessment.py"
    return subprocess.run([sys.executable, str(script), str(request_path), str(response_path)],
                          cwd=tmp_path, capture_output=True, text=True)


def test_shipped_verifier_accepts_valid_receipt(client, telemetry_payload, tmp_path):
    response = client.post("/emergence/assess", headers={"X-API-Key": "test-pro-key"},
                           json=telemetry_payload)
    assert response.status_code == 200
    result = run_verifier(tmp_path, telemetry_payload, response.json())
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["verified"] is True


@pytest.mark.parametrize("tampering", ["request", "output", "receipt"])
def test_shipped_verifier_rejects_tampering(client, telemetry_payload, tmp_path, tampering):
    response = client.post("/emergence/assess", headers={"X-API-Key": "test-pro-key"},
                           json=telemetry_payload).json()
    if tampering == "request":
        telemetry_payload["telemetry"]["transition_counts"]["active"]["success"] = 4
    elif tampering == "output":
        response["prediction"]["expected_steps_to_absorption"] = 99.0
    else:
        response["receipt"]["output_sha256"] = "0" * 64
    result = run_verifier(tmp_path, telemetry_payload, response)
    assert result.returncode == 1
    assert "verification failed" in result.stderr.lower()
