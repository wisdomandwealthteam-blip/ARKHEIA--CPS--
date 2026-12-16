"""
emergence.detection.telemetry
================================
Plain-dataclass telemetry structures with ZERO external dependencies.
This is what emergence.detection.estimation, emergence.prediction, and
emergence.governance actually operate on. The Pydantic version in
emergence.api.schemas is a thin HTTP-validation wrapper around this --
never the other way around. This mirrors the same separation already
proven out in cps_backend (dataclass schemas for core logic, Pydantic
only at the API boundary), and it's why this whole engine's logic layer
is testable in an environment with no FastAPI/Pydantic installed at all.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class State:
    name: str
    is_absorbing: bool


@dataclass(frozen=True)
class Telemetry:
    states: list[State]
    transition_counts: dict[str, dict[str, int]]
    start_state: str
