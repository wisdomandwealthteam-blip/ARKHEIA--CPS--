"""Bounded, demo-only Mandate verification; never authorizes execution.

Every call creates independent random signers, an audit key and a memory-only
ledger. No environment configuration, secret files or production trust are used
for demo evaluation. The only production input is a validated public snapshot.
"""
from __future__ import annotations

import re
import secrets
import threading
import time
from typing import Any, Callable

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from arkheia_clearance import artifacts as A, wire
from arkheia_clearance.engine import ClearanceEngine, decode_reason, verify_permit
from arkheia_clearance.policy import POLICY_VERSION, Policy
from arkheia_clearance.receipts import verify_chain
from arkheia_clearance.u import WIRE_INT_MAX

DEMO_SCHEMA = "ARKHEIA/clearance/demo-verify/response/v1"
SCENARIOS = ("compliant", "budget_escalation", "tampered_sig")
MAX_BODY_BYTES = 1024
BODY_TIMEOUT_SECONDS = 5
RATE_CAPACITY = 12
RATE_REFILL_PER_SECOND = 0.5
MAX_CONCURRENT = 2
_HEX64 = re.compile(r"[0-9a-f]{64}")


class DemoAdmission:
    """One scalar token bucket and nonblocking semaphore per worker, no client map."""

    def __init__(self, *, capacity: int = RATE_CAPACITY,
                 refill_per_second: float = RATE_REFILL_PER_SECOND,
                 concurrency: int = MAX_CONCURRENT,
                 clock: Callable[[], float] = time.monotonic) -> None:
        if capacity <= 0 or refill_per_second <= 0 or concurrency <= 0:
            raise ValueError("demo limits must be positive")
        self._capacity = capacity
        self._refill = refill_per_second
        self._clock = clock
        self._tokens = float(capacity)
        self._updated = clock()
        self._lock = threading.Lock()
        self._slots = threading.BoundedSemaphore(concurrency)

    def acquire(self) -> str | None:
        with self._lock:
            now = self._clock()
            elapsed = max(0.0, now - self._updated)
            self._tokens = min(self._capacity, self._tokens + elapsed * self._refill)
            self._updated = now
            if self._tokens < 1:
                return "rate_limited"
            # Failed/invalid attempts also consume a token; no unbounded retry work.
            self._tokens -= 1
        if not self._slots.acquire(blocking=False):
            return "demo_busy"
        return None

    def release(self) -> None:
        self._slots.release()


# Constant-size process state only; keys, requests and engines are never cached.
admission = DemoAdmission()


def parse_request(raw: bytes) -> str:
    """Closed raw-byte parsing, not Pydantic coercion of caller input."""
    if type(raw) is not bytes or len(raw) > MAX_BODY_BYTES:
        raise wire.Malformed()
    obj = wire.closed(wire.parse_body(raw), frozenset({"scenario"}))
    scenario = obj["scenario"]
    if type(scenario) is not str or scenario not in SCENARIOS:
        raise wire.Malformed()
    return scenario


def unavailable_telemetry() -> dict[str, Any]:
    return {"available": False, "policy_version": None, "lamport": None,
            "length": None, "chain_head": None}


def read_telemetry(service: Any) -> dict[str, Any]:
    """Read one coherent public head; never dispatch a mutation or expose keys."""
    try:
        if service.engine is None:
            return unavailable_telemetry()
        head = service.engine.head_snapshot()
        policy, lamport, length, chain_head = (
            head.get(k) for k in ("policy_version", "lamport", "length", "head_hash"))
        if (type(policy) is not str or not policy
                or any(type(v) is not int or not 0 <= v <= WIRE_INT_MAX for v in (lamport, length))
                or type(chain_head) is not str or _HEX64.fullmatch(chain_head) is None):
            return unavailable_telemetry()
        return {"available": True, "policy_version": policy, "lamport": lamport,
                "length": length, "chain_head": chain_head}
    except Exception:
        # Missing/corrupt/unavailable production telemetry must not disable demos.
        return unavailable_telemetry()


def _fresh_signer() -> wire.Signer:
    # Generate a private-key object directly; do not export or persist its seed.
    key = Ed25519PrivateKey.generate()
    public = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    return wire.Signer(key, public.hex())


def verify_demo(scenario: str, telemetry: dict[str, Any]) -> dict[str, Any]:
    """Evaluate a fixed signed artifact with the actual v1.0.1 policy/engine."""
    if type(scenario) is not str or scenario not in SCENARIOS:
        raise wire.Malformed()
    engine_signer, issuer, actor = (_fresh_signer() for _ in range(3))
    audit_key = secrets.token_bytes(32)
    engine = ClearanceEngine(
        signer=engine_signer, audit_key=audit_key, custos_issuers=[issuer.public_hex],
        sensors=(), release_authorities=(), policy=Policy(), ledger_path=None)
    if engine.policy.policy_version != "arkheia.mandate-aegis/1.0.1":
        raise RuntimeError("demo policy version mismatch")

    lease = A.lease(issuer, holder=actor.public_hex, lease_id=secrets.token_hex(16),
                    scopes=("demo.transfer",), max_amount=10000, lamport_issued=0,
                    ttl=100, swarm_id="isolated-demo")
    amount = 250000 if scenario == "budget_escalation" else 4500
    request = A.mandate(actor, mandate_id=secrets.token_hex(16), lamport=1,
                        mcp_name="demo.transfer", pool=amount,
                        allocations=(("demo-recipient", 10000),), lease_obj=lease)
    if scenario == "tampered_sig":
        # Keep valid signature structure; flip one bit after signing, without re-signing.
        sig = bytearray.fromhex(request["sig"])
        sig[0] ^= 1
        request["sig"] = sig.hex()
    raw = A.to_bytes(request)  # exact JCS of the full signed (or tampered) request
    lease_valid = wire.ed25519_verify(
        issuer.public_hex, lease["sig"], wire.signing_input(wire.DOMAIN_LEASE, lease, "sig"))
    request_valid = wire.ed25519_verify(
        actor.public_hex, request["sig"], wire.signing_input(wire.DOMAIN_MANDATE, request, "sig"))
    response = engine.verify_mandate(raw)
    records = engine.records()
    if len(records) != 1:
        raise RuntimeError("demo receipt count mismatch")
    receipt = records[0]  # includes real signed denied receipts, not an unsigned synthetic verdict
    chain = verify_chain(records, engine.trusted_keys())
    receipt_valid = chain["valid"] is True
    reason = decode_reason(receipt, audit_key)
    permit = wire.parse_body(response.body).get("permit") if response.status == 200 else None
    permit_valid = (verify_permit(permit, engine.public_key_hex, current_lamport=engine.clock)
                    if permit is not None else None)
    expected_reason = {"compliant": "OK", "budget_escalation": "BUDGET_ESCALATION",
                       "tampered_sig": "REQUEST_SIG"}[scenario]
    expected_decision = "CLEARED" if expected_reason == "OK" else "REJECTED"
    expected_permit_valid = True if expected_decision == "CLEARED" else None
    request_hash, receipt_hash = wire.sha256_hex(raw), wire.sha256_hex(wire.jcs(receipt))
    # No verified-looking response is emitted if any real crypto/engine invariant fails.
    if (reason != expected_reason or receipt["decision"] != expected_decision
            or response.status != (200 if expected_decision == "CLEARED" else 403)
            or not lease_valid or request_valid != (scenario != "tampered_sig")
            or not receipt_valid or receipt["request_hash"] != request_hash
            or response.receipt_hash != receipt_hash or chain.get("head_hash") != receipt_hash
            or permit_valid is not expected_permit_valid
            or (expected_decision == "REJECTED" and permit is not None)
            or (permit is not None and permit.get("receipt_hash") != receipt_hash)):
        raise RuntimeError("demo verification failed")
    return {
        "schema": DEMO_SCHEMA, "demo": True, "scope": "isolated-memory",
        "execution_permitted": False, "scenario": scenario, "decision": receipt["decision"],
        "verdict": "CLEARED" if reason == "OK" else reason, "audited_reason_code": reason,
        "policy_version": POLICY_VERSION, "canonical_receipt_sha256": receipt_hash,
        "canonical_request_sha256": request_hash,
        "signature_verification": {"lease_valid": lease_valid, "request_valid": request_valid,
                                   "receipt_valid": receipt_valid, "permit_valid": permit_valid},
        "demo_engine_public_key": engine.public_key_hex, "receipt": receipt,
        "permit": permit, "telemetry": telemetry,
    }
