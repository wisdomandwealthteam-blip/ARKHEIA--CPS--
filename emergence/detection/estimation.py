"""Estimate transition models and classifier rates from validated counts.

Sparse unobserved edges are treated as true zeros, not missing probabilities.
An unobserved transient *row*, however, is a data gap and is rejected rather
than silently replaced with a self-loop. Absorbing rows may be unobserved or
contain self-loop counts, but positive outgoing observations are contradictory
and are never discarded. Validation is independent of the HTTP schemas.
"""
from __future__ import annotations

from collections.abc import Mapping
import math
from numbers import Integral, Real

import numpy as np

from emergence.detection.telemetry import Telemetry
from emergence.prediction.absorbing_chain import (
    AbsorptionError,
    SystemState,
    TransitionModel,
    validate_states,
)


def _validated_telemetry(
    request: Telemetry,
) -> tuple[tuple[SystemState, ...], dict[str, dict[str, int]]]:
    """Check all observations, including zero-count and absorbing-state rows.

    Counts must be nonnegative integers. Finite real numbers whose value is
    exactly integral (e.g. 3.0) are accepted; booleans, strings, fractional
    values and non-finite numbers are rejected. Convert to Python integers so
    summing NumPy integer counts cannot overflow a fixed-width accumulator.
    """
    states = tuple(
        SystemState(state.name, bool(state.is_absorbing))
        for state in validate_states(request.states)
    )
    state_by_name = {state.name: state for state in states}
    if not isinstance(request.start_state, str) or request.start_state not in state_by_name:
        raise AbsorptionError("unknown_start_state", f"Unknown state: {request.start_state!r}.")
    if not isinstance(request.transition_counts, Mapping):
        raise AbsorptionError("invalid_transition_counts", "Transition counts must be a mapping of state rows.")

    counts: dict[str, dict[str, int]] = {}
    for source, targets in request.transition_counts.items():
        if not isinstance(source, str) or source not in state_by_name:
            raise AbsorptionError("unknown_transition_state", f"Unknown transition source: {source!r}.")
        if not isinstance(targets, Mapping):
            raise AbsorptionError("invalid_transition_counts", f"Transition row for {source!r} must be a mapping.")
        row: dict[str, int] = {}
        for target, count in targets.items():
            if not isinstance(target, str) or target not in state_by_name:
                raise AbsorptionError("unknown_transition_state", f"Unknown transition target: {target!r}.")
            if isinstance(count, (bool, np.bool_)):
                valid = False
            elif isinstance(count, Integral):
                valid = count >= 0
            elif isinstance(count, Real):
                valid = math.isfinite(count) and count >= 0 and count == int(count)
            else:
                valid = False
            if not valid:
                raise AbsorptionError(
                    "invalid_transition_counts",
                    f"Transition count for {source!r} -> {target!r} must be a finite nonnegative integer.",
                )
            integer_count = int(count)
            if state_by_name[source].is_absorbing and target != source and integer_count > 0:
                raise AbsorptionError(
                    "contradictory_absorbing_observation",
                    f"Absorbing state {source!r} has positive outgoing observations to {target!r}.",
                )
            row[target] = integer_count
        counts[source] = row
    return states, counts


def estimate_model_from_telemetry(request: Telemetry) -> TransitionModel:
    """Build a validated transition model without inventing transient data.

    Unobserved edges have probability zero. Every transient state must have
    at least one outgoing observation; the resulting graph must admit
    absorption from *every* transient state, not just the requested start.
    Absorbing states get their required unit self-loop only after all raw
    observations have been checked for contradictions.
    """
    states, counts = _validated_telemetry(request)
    name_to_idx = {state.name: i for i, state in enumerate(states)}
    matrix = np.zeros((len(states), len(states)))
    for i, state in enumerate(states):
        if state.is_absorbing:
            matrix[i, i] = 1.0
            continue
        targets = counts.get(state.name, {})
        total = sum(targets.values())
        if total == 0:
            raise AbsorptionError(
                "missing_transient_observations",
                f"Transient state {state.name!r} has no positive outgoing observations.",
            )
        for target, count in targets.items():
            matrix[i, name_to_idx[target]] = count / total
    # Do not renormalize: TransitionModel checks stochasticity, absorbing
    # invariants and reachability, and reports any invalid estimate.
    return TransitionModel(states=states, transition_matrix=matrix)


def aggregate_rates_for_classification(
    request: Telemetry, terminal_regime_a: str, terminal_regime_b: str
) -> tuple[float, float, float, float]:
    """Pool forward/backward/terminal counts across transient states.

    Forward/backward follow the order of the transient state definitions.
    This convention is meaningful for a linear progression, not an arbitrary
    graph. All raw counts are validated, even rows excluded from pooling.
    """
    states, counts = _validated_telemetry(request)
    absorbing_names = {state.name for state in states if state.is_absorbing}
    if (
        terminal_regime_a not in absorbing_names
        or terminal_regime_b not in absorbing_names
        or terminal_regime_a == terminal_regime_b
    ):
        raise AbsorptionError("invalid_terminal_regimes", "Classifier terminal regimes must be distinct absorbing states.")
    transient_names = [state.name for state in states if not state.is_absorbing]
    transient_order = {name: i for i, name in enumerate(transient_names)}
    forward_count = backward_count = terminal_a_count = terminal_b_count = 0
    total_count = 0

    for source, targets in counts.items():
        if source not in transient_order:
            continue
        from_pos = transient_order[source]
        for target, count in targets.items():
            total_count += count
            if target == terminal_regime_a:
                terminal_a_count += count
            elif target == terminal_regime_b:
                terminal_b_count += count
            elif target in transient_order:
                to_pos = transient_order[target]
                if to_pos > from_pos:
                    forward_count += count
                elif to_pos < from_pos:
                    backward_count += count
                # Self-loops count in the total, but not as progress.

    if total_count == 0:
        raise AbsorptionError("missing_transient_observations", "No transient-state transitions found in telemetry.")
    return (
        forward_count / total_count,
        backward_count / total_count,
        terminal_a_count / total_count,
        terminal_b_count / total_count,
    )
