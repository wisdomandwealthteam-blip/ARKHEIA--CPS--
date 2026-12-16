"""Finite-state absorbing Markov chains with explicit numerical safety checks.

Numerical policy (float64, deliberately conservative): input rows must sum to
one within 1e-12 absolute error, with no relative tolerance or normalization.
Entries must be finite and in [0, 1]; declared absorbing rows must be *exact*
unit self-loops. Every transient state, including states unreachable from the
requested start, must have a strictly positive-probability path to absorption.

Before solving, require sigma_min(I-Q) > 1e-12 and cond_2(I-Q) < 1e12. The
absolute singular-value bound also rejects scalar near-zero systems, whose
condition number is always one. These are safety limits, not a claim that
chains outside them are mathematically non-absorbing. Returned probabilities
and their row sums are checked to 1e-10 absolute tolerance. Only roundoff-sized
boundary excursions (<= 1e-10) are clipped; materially invalid outputs are
never normalized, repaired, or returned. Expected times must be finite and
nonnegative (the same roundoff allowance applies at zero).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

import numpy as np


ROW_SUM_TOLERANCE = 1e-12
MIN_SINGULAR_VALUE = 1e-12
MAX_CONDITION_NUMBER = 1e12
RESULT_TOLERANCE = 1e-10


class AbsorptionError(ValueError):
    """A domain failure with a stable machine-readable code and safe message."""

    def __init__(self, code: str, message: str):
        self.code = code
        self.message = message
        super().__init__(message)


@dataclass(frozen=True)
class SystemState:
    """One transient state or absorbing terminal regime."""

    name: str
    is_absorbing: bool


def validate_states(states: Sequence[SystemState]) -> tuple[SystemState, ...]:
    """Validate domain state definitions independently of HTTP schemas."""
    try:
        validated = tuple(states)
    except TypeError as exc:
        raise AbsorptionError("invalid_states", "States must be a nonempty sequence.") from exc
    if not validated:
        raise AbsorptionError("invalid_states", "At least one state is required.")
    names: set[str] = set()
    for state in validated:
        name = getattr(state, "name", None)
        if not isinstance(name, str) or not name.strip():
            raise AbsorptionError("invalid_states", "State names must be nonempty strings.")
        if name in names:
            raise AbsorptionError("invalid_states", f"Duplicate state name: {name!r}.")
        if not isinstance(getattr(state, "is_absorbing", None), (bool, np.bool_)):
            raise AbsorptionError("invalid_states", f"State {name!r} must have a boolean absorbing flag.")
        names.add(name)
    return validated


@dataclass(frozen=True)
class TransitionModel:
    """A validated chain with a copied, read-only float64 transition matrix.

    Rows and columns follow the state order. Validation applies to the whole
    graph, not just a requested starting state's reachable subgraph. Numerical
    conditioning is checked by :func:`compute_absorption` before solving.
    """

    states: Sequence[SystemState]
    transition_matrix: np.ndarray

    def __post_init__(self):
        states = validate_states(self.states)
        n = len(states)
        try:
            if np.iscomplexobj(self.transition_matrix):
                raise AbsorptionError("invalid_matrix", "Transition probabilities must be real numbers.")
            matrix = np.array(self.transition_matrix, dtype=np.float64, copy=True)
        except (TypeError, ValueError, OverflowError) as exc:
            if isinstance(exc, AbsorptionError):
                raise
            raise AbsorptionError("invalid_matrix", "Transition matrix must contain real numeric values.") from exc
        if matrix.shape != (n, n):
            raise AbsorptionError(
                "invalid_matrix", f"Transition matrix shape {matrix.shape} does not match {n} states."
            )
        if not np.all(np.isfinite(matrix)):
            raise AbsorptionError("invalid_matrix", "Transition probabilities must be finite.")
        if np.any(matrix < 0.0) or np.any(matrix > 1.0):
            raise AbsorptionError("invalid_matrix", "Transition probabilities must be in [0, 1].")
        if not np.allclose(matrix.sum(axis=1), 1.0, atol=ROW_SUM_TOLERANCE, rtol=0.0):
            raise AbsorptionError("invalid_matrix", "Transition matrix rows must sum to one.")

        absorbing = [i for i, state in enumerate(states) if state.is_absorbing]
        if not absorbing:
            raise AbsorptionError("no_absorbing_states", "The chain must contain an absorbing state.")
        for i in absorbing:
            expected_row = np.zeros(n)
            expected_row[i] = 1.0
            if not np.array_equal(matrix[i], expected_row):
                raise AbsorptionError(
                    "invalid_absorbing_state",
                    f"Absorbing state {states[i].name!r} must have a pure unit self-loop.",
                )

        # Reverse graph traversal from all absorbing vertices: in a finite
        # chain, reachability from every transient vertex excludes every
        # closed recurrent transient class and implies eventual absorption.
        can_absorb = np.zeros(n, dtype=bool)
        can_absorb[absorbing] = True
        pending = list(absorbing)
        while pending:
            target = pending.pop()
            predecessors = np.flatnonzero((matrix[:, target] > 0.0) & ~can_absorb)
            can_absorb[predecessors] = True
            pending.extend(predecessors.tolist())
        if not np.all(can_absorb):
            stranded = [states[i].name for i in np.flatnonzero(~can_absorb)]
            raise AbsorptionError(
                "non_absorbing_chain",
                f"States have no positive-probability path to absorption: {stranded!r}.",
            )
        matrix.setflags(write=False)
        object.__setattr__(self, "states", states)
        object.__setattr__(self, "transition_matrix", matrix)

    @property
    def transient_indices(self) -> list[int]:
        return [i for i, state in enumerate(self.states) if not state.is_absorbing]

    @property
    def absorbing_indices(self) -> list[int]:
        return [i for i, state in enumerate(self.states) if state.is_absorbing]


@dataclass(frozen=True)
class AbsorptionResult:
    starting_state: str
    regime_probabilities: dict[str, float]
    expected_steps_to_absorption: float


def compute_absorption(model: TransitionModel, start_state_name: str) -> AbsorptionResult:
    """Solve (I-Q) B = R and (I-Q) t = 1 without forming an inverse.

    All validation and numerical failures raise :class:`AbsorptionError`, a
    ValueError subclass; this module has no dependencies on the HTTP layer.
    Starting in an absorbing state remains an error, as in the original API.
    """
    # Revalidate at use time too: callers can deliberately re-enable writes
    # on a NumPy array, or supply mutable duck-typed state definitions.
    model = TransitionModel(model.states, model.transition_matrix)
    transient_idx = model.transient_indices
    absorbing_idx = model.absorbing_indices
    name_to_idx = {state.name: i for i, state in enumerate(model.states)}
    if not isinstance(start_state_name, str) or start_state_name not in name_to_idx:
        raise AbsorptionError("unknown_start_state", f"Unknown state: {start_state_name!r}.")
    start_idx = name_to_idx[start_state_name]
    if start_idx not in transient_idx:
        raise AbsorptionError(
            "absorbing_start_state", f"Starting state {start_state_name!r} is already absorbing."
        )

    Q = model.transition_matrix[np.ix_(transient_idx, transient_idx)]
    R = model.transition_matrix[np.ix_(transient_idx, absorbing_idx)]
    system = np.eye(len(transient_idx)) - Q
    rhs = np.column_stack((R, np.ones(len(transient_idx))))
    try:
        singular_values = np.linalg.svd(system, compute_uv=False)
        smallest = float(singular_values[-1])
        largest = float(singular_values[0])
        if not np.isfinite(smallest) or not np.isfinite(largest) or smallest <= MIN_SINGULAR_VALUE:
            raise AbsorptionError(
                "ill_conditioned_chain", "I-Q is singular or below the minimum singular-value safety bound."
            )
        condition_number = largest / smallest
        if not np.isfinite(condition_number) or condition_number >= MAX_CONDITION_NUMBER:
            raise AbsorptionError(
                "ill_conditioned_chain", "I-Q exceeds the condition-number safety bound."
            )
        solution = np.linalg.solve(system, rhs)
    except np.linalg.LinAlgError as exc:
        raise AbsorptionError("linear_algebra_failure", "The absorption system could not be solved safely.") from exc

    probabilities = solution[:, :-1]
    expected_times = solution[:, -1]
    if (
        not np.all(np.isfinite(solution))
        or np.any(probabilities < -RESULT_TOLERANCE)
        or np.any(probabilities > 1.0 + RESULT_TOLERANCE)
        or not np.allclose(probabilities.sum(axis=1), 1.0, atol=RESULT_TOLERANCE, rtol=0.0)
        or np.any(expected_times < -RESULT_TOLERANCE)
    ):
        raise AbsorptionError(
            "invalid_absorption_result", "Computed probabilities or expected times violate absorption invariants."
        )
    # Bounded clipping only for roundoff at physical boundaries; no
    # renormalization of probabilities and no repair of material errors.
    probabilities = np.clip(probabilities, 0.0, 1.0)
    if not np.allclose(probabilities.sum(axis=1), 1.0, atol=RESULT_TOLERANCE, rtol=0.0):
        raise AbsorptionError("invalid_absorption_result", "Computed probabilities do not sum to one.")
    expected_times = np.maximum(expected_times, 0.0)
    start_pos = transient_idx.index(start_idx)
    return AbsorptionResult(
        starting_state=start_state_name,
        regime_probabilities={
            model.states[index].name: float(probabilities[start_pos, j])
            for j, index in enumerate(absorbing_idx)
        },
        expected_steps_to_absorption=float(expected_times[start_pos]),
    )
