# Emergence AI — Scope, Rigor, and Honest Limitations

## What "detection," "prediction," and "governance" actually mean here

I want to be explicit about this before anything else, because the
requested framing ("detect emergent behavior," "govern emergent
systems") is the kind of language that's easy to oversell. Here's
exactly what each piece computes, in plain terms:

- **Detection** = nearest-neighbor classification of your system's
  *observed* transition rates against a library of *named reference
  points* you (or a domain expert) define. It's explainable: every
  classification comes with the exact distance to every reference
  regime, not a black-box score.
- **Prediction** = exact absorption probabilities into each of N
  possible terminal outcomes, computed via the fundamental-matrix method
  for absorbing Markov chains. This is the SAME technique proven and
  tested in the Scott's Law engine — verified in this session to
  reproduce that engine's exact numbers when given the same 2-outcome
  model.
- **Governance** = ranked, *computed* sensitivity (partial derivatives,
  via finite differences) of your target outcome's probability with
  respect to each tunable parameter. "Recommended interventions" are
  literally "here is which lever has the most numerically-computed
  leverage," not a rule-based advice system.

## What this is NOT (yet), stated plainly

**True multi-agent modeling was requested but is not what's built here.**
Everything in this package models ONE system with a single trajectory
through state-space. Real multi-agent systems — where multiple
independent actors interact, each with their own incentives, and the
emergent behavior comes from their interaction (game theory, mean-field
games, agent-based simulation) — require fundamentally different
mathematics than absorbing Markov chains. I did not build that here,
and I don't want to claim this package does something it doesn't.

If genuine multi-agent modeling is actually needed (not just "multiple
things happening," but genuinely strategic/interactive dynamics between
distinct agents), that's a real, separate, larger project.

**Governance recommendations are not (yet) exposed over the HTTP API.**
This is a real architectural gap: sensitivity analysis requires a
*parametric* model — a function that can rebuild the transition matrix
from a parameter dict. The `/emergence/assess` endpoint estimates a
transition matrix directly from raw counts — there's no parametric
structure to perturb. `rank_interventions` works today, correctly and
tested, as a Python library call where *you* supply the `build_model_fn`
— but exposing this generically over HTTP would need either asking API
callers to also supply a parametric model definition, or automatically
inferring one from the estimated matrix (not yet designed). This is
flagged in the API's own response `notes` field when governance is
requested — it doesn't fail silently.

**The detection library (`DEFAULT_REGIME_LIBRARY`) is illustrative, not
calibrated to any real domain.** The four example regimes are plausible
placeholder reference points, not derived from real data. Before this
is useful for a real customer, someone with domain expertise needs to
define real reference regimes for their actual system — the same way
Scott's Law's constant needed calibration against real telemetry rather
than being trusted as a universal number.

## What IS solidly verified

- The N-state generalization exactly reproduces the already-verified
  2-state Scott's Law results.
- The sparse telemetry format correctly handles non-linear state graphs.
- The sensitivity-analysis governance function correctly identified a
  real structural symmetry in a test model.
- Core logic has zero external dependencies beyond numpy — testable
  without FastAPI/Pydantic installed, mirroring cps_backend's architecture.
