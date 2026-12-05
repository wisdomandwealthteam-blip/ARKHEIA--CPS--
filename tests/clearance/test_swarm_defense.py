"""Swarm-defense policy rules (all opt-in; default Policy stays byte-identical).

Rule 1 — policy-level global tool allowlist (``allowed_tools``).
Rule 2 — hard fan-out caps: distinct delegates per lease (``max_children_per_lease``,
         hard CHAIN_LINK) and an Aegis observation ceiling (``hard_fanout_limit``).
Rule 3 — cumulative per-lease / per-hop spend (``enforce_lease_budget``) and the
         ALLOW-state velocity ceiling (``allow_min_interval``).

Each ledger-fold rule is also checked across a restart: a rebooted engine must
reject exactly what the live engine would have rejected.
"""
from __future__ import annotations

import pytest

from arkheia_clearance import artifacts as A
from arkheia_clearance.aegis import ALLOW, X_STAR
from arkheia_clearance.policy import Policy, PolicyError

POOL = 1_000_000


def _hop(world, delegator, delegate, lease_obj, *, max_amount=10**20):
    return A.delegation(delegator, delegate=delegate.public_hex, lease_id=lease_obj["lease_id"],
                        scopes=("payments.transfer",), max_amount=max_amount,
                        lamport_issued=1, ttl=4_000)


# ----------------------------------------------------------------- Rule 1: tool allowlist
def test_allowed_tools_rejects_lease_granted_tool_as_hard(make_harness, world):
    h = make_harness(policy=Policy(allowed_tools=frozenset({"payments.quote"})))
    a = world.agent("alpha")
    r, reason = h.mandate(world.mandate(a, world.lease(a, issued=0), t=h.t(), tag="al-1"))
    assert (r.status, reason) == (403, "ACTION_OUT_OF_SCOPE")
    assert h.state(a) == X_STAR  # hard: the authenticated actor is quarantined


def test_allowed_tools_permits_listed_tool(make_harness, world):
    h = make_harness(policy=Policy(allowed_tools=frozenset({"payments.quote"})))
    a = world.agent("alpha")
    m = world.mandate(a, world.lease(a, issued=0), t=h.t(), tag="al-2", mcp_name="payments.quote")
    r, reason = h.mandate(m)
    assert (r.status, reason) == (200, "OK") and h.state(a) == ALLOW


# ------------------------------------------------------- Rule 2: per-lease fan-out cap
def test_fanout_cap_same_child_does_not_count_twice(make_harness, world):
    h = make_harness(policy=Policy(max_children_per_lease=1))
    a, c = world.agent("alpha"), world.agent("charlie")
    lease_a = world.lease(a, issued=0)
    hop = _hop(world, a, c, lease_a)
    for tag in ("fc-1", "fc-2"):
        r, reason = h.mandate(world.mandate(c, lease_a, t=h.t(), tag=tag, delegations=[hop]))
        assert (r.status, reason) == (200, "OK"), tag


def test_fanout_cap_excess_child_is_hard_chain_link(make_harness, world):
    h = make_harness(policy=Policy(max_children_per_lease=1))
    a, c, d = world.agent("alpha"), world.agent("charlie"), world.agent("dave")
    lease_a = world.lease(a, issued=0)
    assert h.mandate(world.mandate(c, lease_a, t=h.t(), tag="fx-1", delegations=[_hop(world, a, c, lease_a)]))[0].status == 200
    r, reason = h.mandate(world.mandate(d, lease_a, t=h.t(), tag="fx-2", delegations=[_hop(world, a, d, lease_a)]))
    assert (r.status, reason) == (403, "CHAIN_LINK")
    assert h.state(a) == X_STAR    # the over-delegating grantor is the culprit
    assert h.state(d) == ALLOW     # the excess child itself is not quarantined


def test_fanout_cap_children_survive_ledger_restart(tmp_path, make_harness, world):
    path, pol = tmp_path / "ledger.jsonl", Policy(max_children_per_lease=1)
    h1 = make_harness(ledger_path=path, policy=pol)
    a, c, d = world.agent("alpha"), world.agent("charlie"), world.agent("dave")
    lease_a = world.lease(a, issued=0)
    assert h1.mandate(world.mandate(c, lease_a, t=h1.t(), tag="fr-1", delegations=[_hop(world, a, c, lease_a)]))[0].status == 200
    h2 = make_harness(ledger_path=path, policy=pol)  # "reboot": state is the ledger fold
    assert h2.e._lease_children == h1.e._lease_children
    r, reason = h2.mandate(world.mandate(d, lease_a, t=h2.t(), tag="fr-2", delegations=[_hop(world, a, d, lease_a)]))
    assert (r.status, reason) == (403, "CHAIN_LINK") and h2.state(a) == X_STAR


# -------------------------------------------------- Rule 2: Aegis hard fan-out ceiling
def test_observed_fanout_above_hard_limit_is_immediate_x_star(make_harness, world):
    h = make_harness(policy=Policy(hard_fanout_limit=8))
    a = world.agent("alpha")
    r, reason = h.aegis(world.observe(a, t=h.t(), fanout=9))
    assert (r.status, reason) == (200, "OK") and h.state(a) == X_STAR


def test_observed_fanout_at_or_below_hard_limit_uses_drift_only(make_harness, world, h):
    hh = make_harness(policy=Policy(hard_fanout_limit=8))
    a = world.agent("alpha")
    assert hh.aegis(world.observe(a, t=hh.t(), fanout=8))[0].status == 200
    assert hh.state(a) == ALLOW
    # Without the limit the same burst saturates at w_fanout_bps and cannot reach X*.
    assert h.aegis(world.observe(a, t=h.t(), fanout=9))[0].status == 200
    assert h.state(a) == ALLOW


# --------------------------------------------- Rule 3: cumulative per-lease spend
def test_cumulative_lease_spend_across_mandates_is_budget_escalation(make_harness, world):
    h = make_harness(policy=Policy(enforce_lease_budget=True))
    a = world.agent("alpha")
    lease_a = world.lease(a, issued=0, max_amount=POOL + POOL // 2)
    assert h.mandate(world.mandate(a, lease_a, t=h.t(), tag="sp-1", pool=POOL))[0].status == 200
    r, reason = h.mandate(world.mandate(a, lease_a, t=h.t(), tag="sp-2", pool=POOL))
    assert (r.status, reason) == (403, "BUDGET_ESCALATION")
    assert h.state(a) == X_STAR


def test_cumulative_hop_spend_is_capped_even_under_a_larger_root_lease(make_harness, world):
    h = make_harness(policy=Policy(enforce_lease_budget=True))
    a, c = world.agent("alpha"), world.agent("charlie")
    lease_a = world.lease(a, issued=0, max_amount=10 * POOL)
    hop = _hop(world, a, c, lease_a, max_amount=POOL + POOL // 2)
    assert h.mandate(world.mandate(c, lease_a, t=h.t(), tag="hp-1", pool=POOL, delegations=[hop]))[0].status == 200
    r, reason = h.mandate(world.mandate(c, lease_a, t=h.t(), tag="hp-2", pool=POOL, delegations=[hop]))
    assert (r.status, reason) == (403, "BUDGET_ESCALATION")


def test_lease_spend_survives_ledger_restart(tmp_path, make_harness, world):
    path, pol = tmp_path / "ledger.jsonl", Policy(enforce_lease_budget=True)
    h1 = make_harness(ledger_path=path, policy=pol)
    a = world.agent("alpha")
    lease_a = world.lease(a, issued=0, max_amount=POOL + POOL // 2)
    assert h1.mandate(world.mandate(a, lease_a, t=h1.t(), tag="sr-1", pool=POOL))[0].status == 200
    h2 = make_harness(ledger_path=path, policy=pol)  # "reboot"
    assert h2.e._lease_spent == h1.e._lease_spent
    r, reason = h2.mandate(world.mandate(a, lease_a, t=h2.t(), tag="sr-2", pool=POOL))
    assert (r.status, reason) == (403, "BUDGET_ESCALATION")


# --------------------------------------------- Rule 3: ALLOW-state velocity ceiling
def test_allow_min_interval_throttles_burst_without_quarantine(make_harness, world):
    h = make_harness(policy=Policy(allow_min_interval=5))
    a = world.agent("alpha")
    lease_a = world.lease(a, issued=0)
    t1 = h.t()
    assert h.mandate(world.mandate(a, lease_a, t=t1, tag="vi-1"))[0].status == 200
    r, reason = h.mandate(world.mandate(a, lease_a, t=t1 + 2, tag="vi-2"))
    assert (r.status, reason) == (403, "THROTTLED")
    assert h.state(a) == ALLOW  # a velocity breach is throttled, not quarantined
    assert h.mandate(world.mandate(a, lease_a, t=t1 + 5, tag="vi-3"))[0].status == 200


# -------------------------------------------------------------- policy validation
@pytest.mark.parametrize("kw", [
    {"allowed_tools": ("payments.quote",)},       # not a frozenset
    {"allowed_tools": frozenset({""})},           # empty tool name
    {"max_children_per_lease": 0},
    {"hard_fanout_limit": 0},
    {"enforce_lease_budget": 1},                  # not a bool
    {"allow_min_interval": -1},
])
def test_swarm_defense_policy_fields_are_validated(kw):
    with pytest.raises(PolicyError):
        Policy(**kw).validate()


def test_default_policy_disables_every_swarm_defense_rule():
    p = Policy().validate()
    assert (p.allowed_tools, p.max_children_per_lease, p.hard_fanout_limit,
            p.enforce_lease_budget, p.allow_min_interval) == (None, None, None, False, 0)
