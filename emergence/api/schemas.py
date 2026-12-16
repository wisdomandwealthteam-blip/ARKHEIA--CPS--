"""Strict HTTP contracts for deterministic, bounded emergence assessments."""
from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from emergence.detection.telemetry import Telemetry, State

MAX_STATES = 128
MAX_COUNT = 10**15
Name = Annotated[str, Field(min_length=1, max_length=128, pattern=r"^\S(?:.*\S)?$")]
Count = Annotated[int, Field(strict=True, ge=0, le=MAX_COUNT)]
Rate = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]


class StrictRequestModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class StateSpec(StrictRequestModel):
    name: Name
    is_absorbing: bool


class TelemetryRequest(StrictRequestModel):
    states: list[StateSpec] = Field(min_length=2, max_length=MAX_STATES)
    transition_counts: dict[Name, dict[Name, Count]]
    start_state: Name

    @model_validator(mode="after")
    def _validate_structure(self) -> "TelemetryRequest":
        state_names = {s.name for s in self.states}
        if len(state_names) != len(self.states):
            raise ValueError("State names must be unique.")
        if self.start_state not in state_names:
            raise ValueError(f"start_state '{self.start_state}' not in states list.")
        absorbing_names = {s.name for s in self.states if s.is_absorbing}
        if not absorbing_names:
            raise ValueError("At least one absorbing state is required.")
        if len(absorbing_names) == len(self.states):
            raise ValueError("At least one transient state is required.")
        if self.start_state in absorbing_names:
            raise ValueError("start_state must be transient.")
        for source, targets in self.transition_counts.items():
            if source not in state_names:
                raise ValueError(f"transition_counts references unknown state '{source}'.")
            for target, count in targets.items():
                if target not in state_names:
                    raise ValueError(f"transition_counts references unknown target '{target}'.")
                if source in absorbing_names and target != source and count > 0:
                    raise ValueError("Absorbing states cannot have positive outgoing counts.")
        return self

    def to_domain(self) -> Telemetry:
        return Telemetry(
            states=[State(s.name, s.is_absorbing) for s in self.states],
            transition_counts=self.transition_counts,
            start_state=self.start_state,
        )


class RegimeReferenceSpec(StrictRequestModel):
    name: Name
    forward_rate: Rate
    backward_rate: Rate
    terminal_rate_a: Rate
    terminal_rate_b: Rate
    description: str = Field(default="", max_length=2000)


class AssessRequest(StrictRequestModel):
    telemetry: TelemetryRequest
    target_regime_for_governance: Name | None = None
    custom_regime_library: list[RegimeReferenceSpec] | None = Field(
        default=None, min_length=1, max_length=128
    )
    bootstrap_samples: int = Field(default=300, ge=50, le=5000)

    @model_validator(mode="after")
    def _validate_regime_names(self) -> "AssessRequest":
        if self.custom_regime_library:
            names = [r.name for r in self.custom_regime_library]
            if len(set(names)) != len(names):
                raise ValueError("Custom regime names must be unique.")
        if self.target_regime_for_governance is not None:
            absorbing = {s.name for s in self.telemetry.states if s.is_absorbing}
            if self.target_regime_for_governance not in absorbing:
                raise ValueError("Governance target must name an absorbing regime.")
        return self


class DetectionSection(BaseModel):
    closest_regime: str
    distance: float
    confidence: str
    all_distances: dict[str, float]


class PredictionSection(BaseModel):
    regime_probabilities: dict[str, float]
    expected_steps_to_absorption: float
    confidence_interval: dict[str, list[float]] | None = None


class InterventionSection(BaseModel):
    rank: int
    parameter: str
    direction: str
    sensitivity: float


class AssessmentReceipt(BaseModel):
    model_config = ConfigDict(extra="forbid")
    algorithm: Literal["sha256"] = "sha256"
    canonicalization: Literal["emergence-json-v1"] = "emergence-json-v1"
    assessment_version: Literal["0.2.0"] = "0.2.0"
    input_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    output_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    assessment_id: str = Field(pattern=r"^[0-9a-f]{64}$")


class AssessResponse(BaseModel):
    detection: DetectionSection
    prediction: PredictionSection
    governance: list[InterventionSection] = Field(default_factory=list)
    notes: list[str]
    receipt: AssessmentReceipt
