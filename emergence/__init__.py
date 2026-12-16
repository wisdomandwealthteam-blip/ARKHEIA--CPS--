"""
emergence — detection, prediction, and governance for staged/multi-state
systems, built on verified absorbing Markov chain mathematics (the same
core math validated in the Scott's Law engine, generalized from 2 to N
absorbing outcome regimes).
"""
from emergence.detection.classifier import (
    DEFAULT_REGIME_LIBRARY, RegimeReference, DetectionResult, classify_regime,
)
from emergence.detection.estimation import (
    aggregate_rates_for_classification, estimate_model_from_telemetry,
)
from emergence.detection.telemetry import State, Telemetry
from emergence.governance.interventions import InterventionRecommendation, rank_interventions
from emergence.prediction.absorbing_chain import (
    AbsorptionResult, SystemState, TransitionModel, compute_absorption,
)

__all__ = [
    "DEFAULT_REGIME_LIBRARY", "RegimeReference", "DetectionResult", "classify_regime",
    "aggregate_rates_for_classification", "estimate_model_from_telemetry",
    "State", "Telemetry",
    "InterventionRecommendation", "rank_interventions",
    "AbsorptionResult", "SystemState", "TransitionModel", "compute_absorption",
]

__version__ = "0.2.0"
