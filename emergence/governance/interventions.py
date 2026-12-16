"""
emergence.governance.interventions
=====================================
"Recommended interventions" are computed, not guessed: for each tunable
parameter in the system (forward rate, backward rate, each terminal
rate), we compute the PARTIAL DERIVATIVE of the target regime's
absorption probability with respect to that parameter, via finite
differences on the actual absorbing-chain model. This tells you exactly
which lever has the most leverage on the outcome you care about —
a real, computed ranking, not a rule-of-thumb list.
"""
from __future__ import annotations

from dataclasses import dataclass

from emergence.prediction.absorbing_chain import TransitionModel, compute_absorption


@dataclass(frozen=True)
class InterventionRecommendation:
    parameter_description: str
    current_sensitivity: float  # d(P(target_regime)) / d(parameter), via finite difference
    direction: str  # "increase" or "decrease" -- whichever moves toward the target regime
    rank: int


def rank_interventions(
    build_model_fn,
    base_params: dict[str, float],
    target_regime: str,
    start_state_name: str,
    epsilon: float = 1e-4,
) -> list[InterventionRecommendation]:
    """Compute sensitivity of P(target_regime) to each parameter in
    `base_params`, via central finite differences, and rank by magnitude.

    `build_model_fn` must be a function: dict[str, float] -> TransitionModel
    that constructs the chain from a parameter dict — this keeps the
    sensitivity analysis generic across ANY chain structure, not hardcoded
    to one specific model shape.
    """
    base_model = build_model_fn(base_params)
    base_result = compute_absorption(base_model, start_state_name)
    if target_regime not in base_result.regime_probabilities:
        raise ValueError(
            f"'{target_regime}' is not an absorbing regime in this model. "
            f"Available: {list(base_result.regime_probabilities.keys())}"
        )

    sensitivities = {}
    for param_name, value in base_params.items():
        params_plus = dict(base_params); params_plus[param_name] = value + epsilon
        params_minus = dict(base_params); params_minus[param_name] = value - epsilon

        try:
            p_plus = compute_absorption(
                build_model_fn(params_plus), start_state_name
            ).regime_probabilities[target_regime]
            p_minus = compute_absorption(
                build_model_fn(params_minus), start_state_name
            ).regime_probabilities[target_regime]
        except ValueError:
            # Perturbation pushed a parameter out of a valid range (e.g.,
            # a rate that would make row sums != 1 or go negative) --
            # skip this parameter rather than crash the whole ranking.
            continue

        sensitivity = (p_plus - p_minus) / (2 * epsilon)
        sensitivities[param_name] = sensitivity

    ranked = sorted(sensitivities.items(), key=lambda kv: abs(kv[1]), reverse=True)

    recommendations = []
    for rank, (param_name, sensitivity) in enumerate(ranked, start=1):
        direction = "increase" if sensitivity > 0 else "decrease"
        recommendations.append(
            InterventionRecommendation(
                parameter_description=param_name,
                current_sensitivity=sensitivity,
                direction=direction,
                rank=rank,
            )
        )
    return recommendations
