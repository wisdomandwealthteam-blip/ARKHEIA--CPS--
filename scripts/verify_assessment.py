#!/usr/bin/env python3
"""Verify an emergence-json-v1 receipt; hashes are not digital signatures.

Usage: python scripts/verify_assessment.py request.json response.json
Request normalization uses the installed version's validated AssessRequest.
"""
import argparse
import hashlib
import json
from pathlib import Path
import sys

from emergence.api.schemas import AssessRequest


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode("utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("request", type=Path)
    parser.add_argument("response", type=Path)
    args = parser.parse_args()
    request = AssessRequest.model_validate_json(args.request.read_text(encoding="utf-8"))
    response = json.loads(args.response.read_text(encoding="utf-8"))
    receipt = response.pop("receipt")
    if (receipt["algorithm"] != "sha256" or receipt["canonicalization"] != "emergence-json-v1"
            or receipt["assessment_version"] != "0.2.0"):
        raise ValueError("Unsupported receipt algorithm, canonicalization, or version.")
    input_hash = hashlib.sha256(canonical(request.model_dump(mode="json"))).hexdigest()
    output_hash = hashlib.sha256(canonical(response)).hexdigest()
    assessment_id = hashlib.sha256(
        f"emergence:0.2.0:{input_hash}:{output_hash}".encode("utf-8")
    ).hexdigest()
    if (receipt["input_sha256"] != input_hash or receipt["output_sha256"] != output_hash
            or receipt["assessment_id"] != assessment_id):
        raise ValueError("Assessment receipt verification failed.")
    print(json.dumps({"verified": True, "assessment_id": assessment_id}, sort_keys=True))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, OSError) as exc:
        print(f"Verification failed: {exc}", file=sys.stderr)
        sys.exit(1)
