"""Domain hardening tests: no routes, schemas or HTTP objects are imported."""
from dataclasses import replace

import numpy as np
import pytest

from emergence.detection.estimation import (
    aggregate_rates_for_classification,
    estimate_model_from_telemetry,
)
from emergence.detection.telemetry import State, Telemetry
from emergence.prediction.absorbing_chain import (
    AbsorptionError,
    MAX_CONDITION_NUMBER,
    MIN_SINGULAR_VALUE,
    SystemState,
    TransitionModel,
    compute_absorption,
)


@pytest.fixture
def states():
    return [
        SystemState("active", False),
        SystemState("success", True),
        SystemState("failure", True),
    ]


@pytest.fixture
def valid_matrix():
    return np.array([[0.5, 0.3, 0.2], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]])


@pytest.fixture
def telemetry():
    return Telemetry(
        states=[State("active", False), State("success", True), State("failure", True)],
        transition_counts={"active": {"active": 5, "success": 3, "failure": 2}},
        start_state="active",
    )


def assert_domain_error(code, action):
    with pytest.raises(AbsorptionError) as error:
        action()
    assert isinstance(error.value, ValueError)
    assert error.value.code == code
    assert error.value.message == str(error.value)
    assert error.value.message
    return error.value


def test_preserves_three_state_fixture(telemetry):
    model = estimate_model_from_telemetry(telemetry)
    result = compute_absorption(model, "active")
    assert result.starting_state == "active"
    assert result.regime_probabilities == pytest.approx({"success": 0.6, "failure": 0.4})
    assert sum(result.regime_probabilities.values()) == pytest.approx(1.0)
    assert result.expected_steps_to_absorption == pytest.approx(2.0)
    assert aggregate_rates_for_classification(telemetry, "success", "failure") == pytest.approx(
        (0.0, 0.0, 0.3, 0.2)
    )


def test_uses_solve_not_inverse(states, valid_matrix, monkeypatch):
    def forbidden_inverse(*args, **kwargs):
        raise AssertionError("An explicit inverse must never be used")

    monkeypatch.setattr(np.linalg, "inv", forbidden_inverse)
    result = compute_absorption(TransitionModel(states, valid_matrix), "active")
    assert result.expected_steps_to_absorption == pytest.approx(2.0)


def test_valid_indirect_absorption_with_interleaved_state_order():
    states = [
        SystemState("success", True), SystemState("active", False),
        SystemState("failure", True), SystemState("staging", False),
    ]
    matrix = [
        [1.0, 0.0, 0.0, 0.0],
        [0.0, 0.5, 0.0, 0.5],
        [0.0, 0.0, 1.0, 0.0],
        [0.3, 0.0, 0.2, 0.5],
    ]
    model = TransitionModel(states, matrix)
    result = compute_absorption(model, "active")
    assert result.regime_probabilities == pytest.approx({"success": 0.6, "failure": 0.4})
    assert result.expected_steps_to_absorption == pytest.approx(4.0)
    assert compute_absorption(model, "staging").expected_steps_to_absorption == pytest.approx(2.0)


def test_valid_transient_cycle_with_eventual_absorption():
    model = TransitionModel(
        [SystemState("a", False), SystemState("b", False), SystemState("done", True)],
        [[0.0, 1.0, 0.0], [0.5, 0.0, 0.5], [0.0, 0.0, 1.0]],
    )
    result = compute_absorption(model, "a")
    assert result.regime_probabilities == pytest.approx({"done": 1.0})
    assert result.expected_steps_to_absorption == pytest.approx(4.0)


def test_unused_absorbing_regime_has_zero_probability(states):
    model = TransitionModel(states, [[0, 1, 0], [0, 1, 0], [0, 0, 1]])
    result = compute_absorption(model, "active")
    assert result.regime_probabilities == {"success": 1.0, "failure": 0.0}
    assert result.expected_steps_to_absorption == 1.0


def test_model_copies_and_protects_inputs(states, valid_matrix):
    model = TransitionModel(states, valid_matrix)
    valid_matrix[0] = [1.0, 0.0, 0.0]
    states.clear()
    assert len(model.states) == 3
    assert model.transition_matrix[0, 0] == 0.5
    assert model.transition_matrix.dtype == np.float64
    assert not model.transition_matrix.flags.writeable
    with pytest.raises(ValueError):
        model.transition_matrix[0, 0] = 0.2


def test_compute_revalidates_deliberately_mutated_matrix(states, valid_matrix):
    model = TransitionModel(states, valid_matrix)
    model.transition_matrix.setflags(write=True)
    model.transition_matrix[0] = [1.0, 0.0, 0.0]
    assert_domain_error("non_absorbing_chain", lambda: compute_absorption(model, "active"))


@pytest.mark.parametrize(
    "matrix",
    [
        np.zeros((2, 2)),
        np.zeros((3,)),
        np.zeros((3, 3, 1)),
        [[0.5, 0.5], [1.0]],
        None,
        [["not-a-number", 0, 0], [0, 1, 0], [0, 0, 1]],
        [[0.5 + 0.2j, 0.3, 0.2], [0, 1, 0], [0, 0, 1]],
    ],
    ids=["wrong-shape", "vector", "rank-three", "ragged", "none", "nonnumeric", "complex"],
)
def test_invalid_matrix_shapes_and_types(states, matrix):
    assert_domain_error("invalid_matrix", lambda: TransitionModel(states, matrix))


@pytest.mark.parametrize("value", [np.nan, np.inf, -np.inf])
@pytest.mark.parametrize("position", [(0, 0), (1, 1)])
def test_nonfinite_probabilities_rejected(states, valid_matrix, value, position):
    valid_matrix[position] = value
    assert_domain_error("invalid_matrix", lambda: TransitionModel(states, valid_matrix))


@pytest.mark.parametrize(
    "row",
    [
        [-0.1, 0.6, 0.5],
        [-1e-15, 0.6, 0.4],
        [1.1, 0.0, 0.0],
        [1.0 + 1e-15, 0.0, 0.0],
        [0.5, 0.3, 0.1],
        [0.5, 0.3, 0.2 + 1e-8],
        [0.0, 0.0, 0.0],
    ],
    ids=["negative", "tiny-negative", "over-one", "tiny-over-one", "under-sum", "relative-tolerance-trap", "zero-row"],
)
def test_nonstochastic_rows_rejected_without_repair(states, valid_matrix, row):
    valid_matrix[0] = row
    assert_domain_error("invalid_matrix", lambda: TransitionModel(states, valid_matrix))


@pytest.mark.parametrize(
    "invalid_states",
    [
        [], None,
        [SystemState("", False), SystemState("done", True)],
        [SystemState("   ", False), SystemState("done", True)],
        [SystemState(None, False), SystemState("done", True)],
        [SystemState(123, False), SystemState("done", True)],
        [SystemState("same", False), SystemState("same", True)],
        [SystemState("active", "false"), SystemState("done", True)],
        [object(), SystemState("done", True)],
    ],
    ids=["empty", "none", "empty-name", "whitespace-name", "null-name", "numeric-name", "duplicate", "nonboolean", "not-state"],
)
def test_invalid_state_definitions_rejected(invalid_states):
    assert_domain_error("invalid_states", lambda: TransitionModel(invalid_states, np.eye(2)))


@pytest.mark.parametrize("leak", [0.2, 1e-13])
def test_declared_absorbing_rows_must_be_exact_self_loops(states, valid_matrix, leak):
    valid_matrix[1] = [leak, 1.0 - leak, 0.0]
    assert_domain_error("invalid_absorbing_state", lambda: TransitionModel(states, valid_matrix))


def test_no_absorbing_states_rejected():
    assert_domain_error(
        "no_absorbing_states",
        lambda: TransitionModel([SystemState("a", False), SystemState("b", False)], [[0, 1], [1, 0]]),
    )


@pytest.mark.parametrize(
    "matrix",
    [
        [[1, 0, 0], [0, 0, 1], [0, 0, 1]],
        [[0, 0.5, 0.5], [0, 1, 0], [0, 0, 1]],
        [[0, 0, 1], [0, 1, 0], [0, 0, 1]],
        [[0, 1, 0], [1, 0, 0], [0, 0, 1]],
    ],
    ids=["closed-start", "reachable-closed-branch", "unreachable-closed-class", "closed-two-cycle"],
)
def test_singular_nonabsorbing_classes_rejected(matrix):
    states = [SystemState("a", False), SystemState("b", False), SystemState("done", True)]
    assert_domain_error("non_absorbing_chain", lambda: TransitionModel(states, matrix))


def test_unreachable_closed_cycle_rejected_even_with_valid_start():
    states = [SystemState("start", False), SystemState("x", False), SystemState("y", False), SystemState("done", True)]
    matrix = [[0, 0, 0, 1], [0, 0, 1, 0], [0, 1, 0, 0], [0, 0, 0, 1]]
    assert_domain_error("non_absorbing_chain", lambda: TransitionModel(states, matrix))


def test_scalar_near_zero_system_rejected_despite_condition_number_one():
    escape = 5e-13
    model = TransitionModel(
        [SystemState("active", False), SystemState("done", True)],
        [[1.0 - escape, escape], [0, 1]],
    )
    system = np.array([[1.0 - model.transition_matrix[0, 0]]])
    assert np.linalg.cond(system) == 1.0
    assert np.linalg.svd(system, compute_uv=False)[-1] <= MIN_SINGULAR_VALUE
    assert_domain_error("ill_conditioned_chain", lambda: compute_absorption(model, "active"))


def test_condition_number_bound_independent_of_smallest_singular_value():
    escape = 1.5e-12
    model = TransitionModel(
        [SystemState("a", False), SystemState("b", False), SystemState("done", True)],
        [[0, 1, 0], [0, 1.0 - escape, escape], [0, 0, 1]],
    )
    system = np.eye(2) - model.transition_matrix[:2, :2]
    assert np.linalg.svd(system, compute_uv=False)[-1] > MIN_SINGULAR_VALUE
    assert np.linalg.cond(system) >= MAX_CONDITION_NUMBER
    assert_domain_error("ill_conditioned_chain", lambda: compute_absorption(model, "a"))


def test_small_but_numerically_safe_escape_probability():
    escape = 2.0 ** -20
    model = TransitionModel(
        [SystemState("active", False), SystemState("done", True)],
        [[1.0 - escape, escape], [0, 1]],
    )
    result = compute_absorption(model, "active")
    assert result.regime_probabilities == {"done": 1.0}
    assert result.expected_steps_to_absorption == 1.0 / escape


@pytest.mark.parametrize("operation", ["solve", "svd"])
def test_linear_algebra_exceptions_become_typed_value_errors(states, valid_matrix, monkeypatch, operation):
    def fail(*args, **kwargs):
        raise np.linalg.LinAlgError("internal numerical detail")

    monkeypatch.setattr(np.linalg, operation, fail)
    error = assert_domain_error(
        "linear_algebra_failure", lambda: compute_absorption(TransitionModel(states, valid_matrix), "active")
    )
    assert isinstance(error.__cause__, np.linalg.LinAlgError)
    assert "internal numerical detail" not in error.message


@pytest.mark.parametrize("singular_values", [[0.0], [np.nan], [np.inf]])
def test_bad_singular_value_results_rejected(states, valid_matrix, monkeypatch, singular_values):
    monkeypatch.setattr(np.linalg, "svd", lambda *args, **kwargs: np.array(singular_values))
    assert_domain_error(
        "ill_conditioned_chain", lambda: compute_absorption(TransitionModel(states, valid_matrix), "active")
    )


@pytest.mark.parametrize(
    "solution",
    [
        [[np.nan, 0.4, 2]], [[np.inf, 0.4, 2]], [[-np.inf, 0.4, 2]],
        [[-0.1, 1.1, 2]], [[1.1, -0.1, 2]], [[0.4, 0.4, 2]],
        [[0.6, 0.4 + 2e-10, 2]], [[0.6, 0.4, np.nan]],
        [[0.6, 0.4, np.inf]], [[0.6, 0.4, -np.inf]], [[0.6, 0.4, -0.1]],
    ],
    ids=["nan-prob", "inf-prob", "negative-inf-prob", "negative-prob", "over-one-prob", "sum", "tiny-material-sum", "nan-time", "inf-time", "negative-inf-time", "negative-time"],
)
def test_materially_invalid_solutions_are_not_repaired(states, valid_matrix, monkeypatch, solution):
    monkeypatch.setattr(np.linalg, "solve", lambda *args, **kwargs: np.array(solution))
    assert_domain_error(
        "invalid_absorption_result", lambda: compute_absorption(TransitionModel(states, valid_matrix), "active")
    )


def test_all_solution_rows_validated_not_only_requested_start(monkeypatch):
    model = TransitionModel(
        [SystemState("start", False), SystemState("other", False), SystemState("done", True)],
        [[0, 0, 1], [0, 0.5, 0.5], [0, 0, 1]],
    )
    monkeypatch.setattr(np.linalg, "solve", lambda *args, **kwargs: np.array([[1.0, 1.0], [0.2, 2.0]]))
    assert_domain_error("invalid_absorption_result", lambda: compute_absorption(model, "start"))


def test_only_roundoff_boundary_excursions_are_clipped(states, valid_matrix, monkeypatch):
    monkeypatch.setattr(np.linalg, "solve", lambda *args, **kwargs: np.array([[1.0 + 5e-11, -5e-11, -5e-11]]))
    result = compute_absorption(TransitionModel(states, valid_matrix), "active")
    assert result.regime_probabilities == {"success": 1.0, "failure": 0.0}
    assert result.expected_steps_to_absorption == 0.0


def test_small_sum_roundoff_is_not_silently_renormalized(states, valid_matrix, monkeypatch):
    monkeypatch.setattr(np.linalg, "solve", lambda *args, **kwargs: np.array([[0.6, 0.4 + 5e-11, 2.0]]))
    result = compute_absorption(TransitionModel(states, valid_matrix), "active")
    assert result.regime_probabilities["failure"] == 0.4 + 5e-11
    assert sum(result.regime_probabilities.values()) != 1.0


@pytest.mark.parametrize("start", ["missing", "", None, ["active"]])
def test_unknown_start_state_rejected(states, valid_matrix, start):
    assert_domain_error("unknown_start_state", lambda: compute_absorption(TransitionModel(states, valid_matrix), start))


def test_absorbing_start_state_remains_an_explicit_error(states, valid_matrix):
    assert_domain_error("absorbing_start_state", lambda: compute_absorption(TransitionModel(states, valid_matrix), "success"))


def test_all_absorbing_chain_is_valid_but_has_no_transient_start():
    model = TransitionModel([SystemState("done", True)], [[1.0]])
    assert_domain_error("absorbing_start_state", lambda: compute_absorption(model, "done"))


@pytest.mark.parametrize("count", [-1, -1.0, 0.5, np.nan, np.inf, -np.inf, True, np.bool_(True), "3", None, 1 + 0j])
@pytest.mark.parametrize("operation", [estimate_model_from_telemetry, lambda request: aggregate_rates_for_classification(request, "success", "failure")], ids=["estimate", "aggregate"])
def test_invalid_counts_rejected_by_both_estimators(telemetry, count, operation):
    request = replace(telemetry, transition_counts={"active": {"success": count}})
    assert_domain_error("invalid_transition_counts", lambda: operation(request))


@pytest.mark.parametrize("counts", [None, [], {"active": []}, {"active": None}])
def test_malformed_count_mappings_rejected(telemetry, counts):
    assert_domain_error("invalid_transition_counts", lambda: estimate_model_from_telemetry(replace(telemetry, transition_counts=counts)))


@pytest.mark.parametrize("counts", [{"ghost": {"success": 1}}, {"active": {"ghost": 1}}, {"ghost": {}}, {"active": {"ghost": 0}}, {None: {}}, {"active": {None: 0}}])
def test_unknown_observation_states_rejected_even_for_zero_counts(telemetry, counts):
    assert_domain_error("unknown_transition_state", lambda: estimate_model_from_telemetry(replace(telemetry, transition_counts=counts)))


@pytest.mark.parametrize("name", ["active", "success"])
def test_duplicate_telemetry_states_rejected(telemetry, name):
    request = replace(telemetry, states=telemetry.states + [State(name, False)])
    assert_domain_error("invalid_states", lambda: estimate_model_from_telemetry(request))


def test_unknown_telemetry_start_state_rejected(telemetry):
    assert_domain_error("unknown_start_state", lambda: estimate_model_from_telemetry(replace(telemetry, start_state="ghost")))


@pytest.mark.parametrize("target", ["active", "failure"])
@pytest.mark.parametrize("operation", [estimate_model_from_telemetry, lambda request: aggregate_rates_for_classification(request, "success", "failure")], ids=["estimate", "aggregate"])
def test_positive_outgoing_absorbing_observations_rejected(telemetry, target, operation):
    counts = {**telemetry.transition_counts, "success": {"success": 20, target: 1}}
    assert_domain_error("contradictory_absorbing_observation", lambda: operation(replace(telemetry, transition_counts=counts)))


def test_zero_outgoing_and_self_loop_absorbing_observations_allowed(telemetry):
    counts = {**telemetry.transition_counts, "success": {"success": 4, "active": 0, "failure": 0}, "failure": {}}
    model = estimate_model_from_telemetry(replace(telemetry, transition_counts=counts))
    assert compute_absorption(model, "active").regime_probabilities == pytest.approx({"success": 0.6, "failure": 0.4})


@pytest.mark.parametrize("count", [np.int64(3), np.float64(3.0), 3.0, 3])
def test_integral_numeric_counts_accepted(telemetry, count):
    request = replace(telemetry, transition_counts={"active": {"success": count, "failure": 2}})
    result = compute_absorption(estimate_model_from_telemetry(request), "active")
    assert result.regime_probabilities == pytest.approx({"success": 0.6, "failure": 0.4})


@pytest.mark.parametrize("count", [np.iinfo(np.int64).max, 10 ** 400])
def test_large_integer_counts_sum_without_overflow(telemetry, count):
    request = replace(telemetry, transition_counts={"active": {"success": count, "failure": count}})
    result = compute_absorption(estimate_model_from_telemetry(request), "active")
    assert result.regime_probabilities == {"success": 0.5, "failure": 0.5}


@pytest.mark.parametrize("counts", [{}, {"active": {}}, {"active": {"success": 0, "failure": 0}}])
def test_missing_transient_observations_rejected_without_inventing_self_loop(telemetry, counts):
    assert_domain_error("missing_transient_observations", lambda: estimate_model_from_telemetry(replace(telemetry, transition_counts=counts)))


def test_estimator_rejects_unreachable_closed_class(telemetry):
    request = replace(
        telemetry,
        states=telemetry.states + [State("stranded", False)],
        transition_counts={**telemetry.transition_counts, "stranded": {"stranded": 7}},
    )
    assert_domain_error("non_absorbing_chain", lambda: estimate_model_from_telemetry(request))


def test_estimator_rejects_absence_of_absorbing_states():
    request = Telemetry([State("active", False)], {"active": {"active": 1}}, "active")
    assert_domain_error("no_absorbing_states", lambda: estimate_model_from_telemetry(request))


@pytest.mark.parametrize("terminals", [("success", "success"), ("active", "failure"), ("ghost", "failure")])
def test_aggregation_rejects_invalid_terminal_regimes(telemetry, terminals):
    assert_domain_error("invalid_terminal_regimes", lambda: aggregate_rates_for_classification(telemetry, *terminals))


def test_aggregation_rejects_no_transient_observations(telemetry):
    request = replace(telemetry, transition_counts={"success": {"success": 10}})
    assert_domain_error("missing_transient_observations", lambda: aggregate_rates_for_classification(request, "success", "failure"))
