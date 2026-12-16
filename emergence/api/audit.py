"""Versioned deterministic JSON receipts (integrity hashes, not signatures)."""
from __future__ import annotations

from decimal import Decimal, ROUND_FLOOR, ROUND_HALF_EVEN
import hashlib
import json
import math
from typing import Any

from emergence.api.schemas import AssessmentReceipt

ASSESSMENT_VERSION = "0.2.0"


def canonical_json(value: Any) -> bytes:
    """emergence-json-v1: UTF-8, sorted keys, compact JSON, no NaN/Infinity."""
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def rounded_number(value: float, places: int) -> float:
    if not math.isfinite(value):
        raise ValueError("Assessment outputs must be finite.")
    result = float(Decimal(str(value)).quantize(
        Decimal(1).scaleb(-places), rounding=ROUND_HALF_EVEN
    ))
    return 0.0 if result == 0 else result


def rounded_probabilities(probabilities: dict[str, float]) -> dict[str, float]:
    """Four-decimal largest-remainder rounding sums to exactly 10,000 units.

    Sorting names breaks equal-remainder ties independently of dictionary order.
    Only tiny, validated solver roundoff is normalized, not invalid probabilities.
    """
    if not probabilities or any(
        not math.isfinite(p) or p < 0 or p > 1 for p in probabilities.values()
    ):
        raise ValueError("Invalid regime probability distribution.")
    if not math.isclose(sum(probabilities.values()), 1.0, abs_tol=1e-8, rel_tol=0):
        raise ValueError("Regime probability distribution must sum to one.")
    total = sum(Decimal(str(p)) for p in probabilities.values())
    scaled = {name: Decimal(str(p)) / total * 10000 for name, p in probabilities.items()}
    units = {name: int(p.to_integral_value(rounding=ROUND_FLOOR)) for name, p in scaled.items()}
    remainder = 10000 - sum(units.values())
    ranked = sorted(scaled, key=lambda name: (-(scaled[name] - units[name]), name))
    for name in ranked[:remainder]:
        units[name] += 1
    return {name: units[name] / 10000 for name in sorted(units)}


def make_receipt(normalized_request: dict, assessment: dict) -> AssessmentReceipt:
    input_digest = hashlib.sha256(canonical_json(normalized_request)).hexdigest()
    output_digest = hashlib.sha256(canonical_json(assessment)).hexdigest()
    assessment_id = hashlib.sha256(
        f"emergence:{ASSESSMENT_VERSION}:{input_digest}:{output_digest}".encode("utf-8")
    ).hexdigest()
    return AssessmentReceipt(
        input_sha256=input_digest,
        output_sha256=output_digest,
        assessment_id=assessment_id,
    )
