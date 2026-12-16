"""
emergence.api.routes
=======================
FastAPI implementation of POST /emergence/assess. Thin wrapper: all real
logic lives in emergence.detection / emergence.prediction /
emergence.governance — this module converts the HTTP request to domain
objects, calls those, and shapes the response.
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, status

from emergence.api.audit import make_receipt, rounded_number, rounded_probabilities
from emergence.api.schemas import (
    AssessRequest, AssessResponse, DetectionSection,
    PredictionSection, InterventionSection,
)
from emergence.detection.classifier import (
    DEFAULT_REGIME_LIBRARY, RegimeReference, classify_regime,
)
from emergence.detection.estimation import (
    aggregate_rates_for_classification, estimate_model_from_telemetry,
)
from emergence.prediction.absorbing_chain import compute_absorption

router = APIRouter(prefix="/emergence", tags=["emergence"])


@router.post("/assess", response_model=AssessResponse)
def assess(req: AssessRequest) -> AssessResponse:
    telemetry = req.telemetry.to_domain()
    notes: list[str] = []

    try:
        model = estimate_model_from_telemetry(telemetry)
        prediction = compute_absorption(model, telemetry.start_state)
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": getattr(e, "code", "invalid_transition_model"), "message": str(e)},
        ) from e

    absorbing_names = [s.name for s in telemetry.states if s.is_absorbing]
    if len(absorbing_names) < 2:
        notes.append(
            "Only one absorbing regime defined — detection/classification "
            "against forward/backward/terminal rates works best with at "
            "least two distinct terminal regimes to compare against."
        )
        detection_section = DetectionSection(
            closest_regime="n/a", distance=0.0, confidence="n/a", all_distances={}
        )
    else:
        try:
            library = (
                [
                    RegimeReference(
                        r.name, r.forward_rate, r.backward_rate,
                        r.terminal_rate_a, r.terminal_rate_b, r.description,
                    )
                    for r in req.custom_regime_library
                ]
                if req.custom_regime_library
                else DEFAULT_REGIME_LIBRARY
            )
            f, b, ta, tb = aggregate_rates_for_classification(
                telemetry, absorbing_names[0], absorbing_names[1]
            )
            detection = classify_regime(f, b, ta, tb, library=library)
            detection_section = DetectionSection(
                closest_regime=detection.closest_regime,
                distance=rounded_number(detection.distance, 4),
                confidence=detection.confidence,
                all_distances={k: rounded_number(v, 4) for k, v in sorted(detection.all_distances.items())},
            )
            if len(absorbing_names) > 2:
                notes.append(
                    f"Detection compared only the first two absorbing regimes "
                    f"({absorbing_names[0]!r}, {absorbing_names[1]!r}) — this "
                    f"model has {len(absorbing_names)}. Full N-regime "
                    f"classification against a richer reference library is a "
                    f"planned extension, not yet implemented."
                )
        except ValueError as e:
            notes.append(f"Detection skipped: {e}")
            detection_section = DetectionSection(
                closest_regime="n/a", distance=0.0, confidence="n/a", all_distances={}
            )

    prediction_section = PredictionSection(
        regime_probabilities=rounded_probabilities(prediction.regime_probabilities),
        expected_steps_to_absorption=rounded_number(prediction.expected_steps_to_absorption, 3),
        confidence_interval=None,
    )

    governance_sections: list[InterventionSection] = []
    if req.target_regime_for_governance:
        notes.append(
            "Governance recommendations require a parametric model-builder "
            "function, which this generic endpoint does not have (the "
            "estimated model is a fixed matrix, not parameterized). "
            "Sensitivity-based intervention ranking is available via the "
            "Python library directly (emergence.governance.interventions."
            "rank_interventions) for callers who define their own "
            "parametric model — see docs/GOVERNANCE_VIA_API.md for why "
            "this isn't (yet) exposed as a generic HTTP capability."
        )

    assessment = {
        "detection": detection_section.model_dump(mode="json"),
        "prediction": prediction_section.model_dump(mode="json"),
        "governance": [section.model_dump(mode="json") for section in governance_sections],
        "notes": notes,
    }
    return AssessResponse(
        detection=detection_section,
        prediction=prediction_section,
        governance=governance_sections,
        notes=notes,
        receipt=make_receipt(req.model_dump(mode="json"), assessment),
    )
