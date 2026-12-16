"""
emergence.detection.classifier
=================================
"Detection" here means: given a system's OBSERVED transition rates
(estimated from telemetry, same method as Scott's Law's Phase 1), compare
them against a library of named reference regimes and report which one
the observed behavior most closely resembles, plus a distance/confidence
measure. This is nearest-neighbor classification against known reference
points — not black-box pattern mysticism. Every classification is
explainable by pointing at exactly which reference regime it's closest to
and by how much.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class RegimeReference:
    """A named, human-defined reference point in rate-space. You define
    these based on domain knowledge of what 'healthy,' 'stagnant,' etc.
    actually look like for YOUR system — this library is not universal,
    it's meant to be customized per deployment."""
    name: str
    forward_rate: float
    backward_rate: float
    terminal_rate_a: float  # rate toward regime A (e.g., "success")
    terminal_rate_b: float  # rate toward regime B (e.g., "collapse")
    description: str


DEFAULT_REGIME_LIBRARY = [
    RegimeReference("healthy_growth", forward_rate=0.55, backward_rate=0.05,
                     terminal_rate_a=0.30, terminal_rate_b=0.02,
                     description="Strong forward progress, low regression, low collapse risk."),
    RegimeReference("stagnation", forward_rate=0.20, backward_rate=0.20,
                     terminal_rate_a=0.05, terminal_rate_b=0.05,
                     description="Forward and backward nearly balanced; system is stuck, not failing."),
    RegimeReference("collapse_risk", forward_rate=0.15, backward_rate=0.10,
                     terminal_rate_a=0.02, terminal_rate_b=0.25,
                     description="Elevated terminal-failure rate relative to forward progress."),
    RegimeReference("chaotic", forward_rate=0.30, backward_rate=0.30,
                     terminal_rate_a=0.15, terminal_rate_b=0.15,
                     description="High volatility in both directions; unpredictable, not simply slow."),
]


@dataclass(frozen=True)
class DetectionResult:
    observed: dict[str, float]
    closest_regime: str
    distance: float
    all_distances: dict[str, float]
    confidence: str  # "high" / "moderate" / "low", based on how much closer the best match is


def classify_regime(
    observed_forward: float,
    observed_backward: float,
    observed_terminal_a: float,
    observed_terminal_b: float,
    library: list[RegimeReference] | None = None,
) -> DetectionResult:
    library = library or DEFAULT_REGIME_LIBRARY
    obs_vec = np.array([observed_forward, observed_backward, observed_terminal_a, observed_terminal_b])

    distances = {}
    for ref in library:
        ref_vec = np.array([ref.forward_rate, ref.backward_rate, ref.terminal_rate_a, ref.terminal_rate_b])
        distances[ref.name] = float(np.linalg.norm(obs_vec - ref_vec))

    sorted_regimes = sorted(distances.items(), key=lambda kv: kv[1])
    closest_name, closest_dist = sorted_regimes[0]

    # Confidence: how much closer is the best match than the SECOND best?
    # A large gap = confident classification. A small gap = ambiguous,
    # sitting between two reference regimes.
    if len(sorted_regimes) > 1:
        second_dist = sorted_regimes[1][1]
        gap = second_dist - closest_dist
        if gap > 0.15:
            confidence = "high"
        elif gap > 0.05:
            confidence = "moderate"
        else:
            confidence = "low"
    else:
        confidence = "high"

    return DetectionResult(
        observed={
            "forward_rate": observed_forward, "backward_rate": observed_backward,
            "terminal_rate_a": observed_terminal_a, "terminal_rate_b": observed_terminal_b,
        },
        closest_regime=closest_name,
        distance=closest_dist,
        all_distances=distances,
        confidence=confidence,
    )
