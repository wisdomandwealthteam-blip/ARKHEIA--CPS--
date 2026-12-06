"""Production transport admission, separate from the v1.0.1 policy clock.

The deterministic kernel remains usable for isolated golden/demo audits. Every
network transport must use ClearanceService: only a structurally valid request
attributed to configured trust or a previously cleared actor reaches its ledger.
Ingress rejects use an independent, bounded, domain-separated signed audit ring;
no caller-supplied identity, body or authoritative Lamport tick is retained.
"""
from __future__ import annotations

import threading
import time
from collections import deque
from typing import Callable

from . import wire
from .engine import AEGIS_EP, MANDATE_EP, REASONS, opaque_rejection
from .schemas import SigCheck, parse_mandate, parse_observation, parse_release

MAX_BODY_BYTES = 65_536
BODY_TIMEOUT_SECONDS = 5
MAX_CONCURRENT = 8
RATE_CAPACITY = 128
RATE_REFILL_PER_SECOND = 32
MAX_REJECTION_RECORDS = 128
NANOSECONDS = 1_000_000_000
DOMAIN_INGRESS = b"ARKHEIA/clearance/ingress-rejection/v1"
_RANK = {code: i for i, code in enumerate(REASONS)}


class Admission:
    """One scalar token bucket and nonqueued semaphore, never a client/IP map."""

    def __init__(self, *, capacity=RATE_CAPACITY, refill_per_second=RATE_REFILL_PER_SECOND,
                 concurrency=MAX_CONCURRENT, clock: Callable[[], int] = time.monotonic_ns):
        if any(type(v) is not int or v <= 0 for v in (capacity, refill_per_second, concurrency)):
            raise ValueError("ingress limits must be positive")
        self.capacity = capacity
        self.refill = refill_per_second
        self.clock = clock
        self.tokens = capacity * NANOSECONDS
        self.updated = clock()
        self.lock = threading.Lock()
        self.slots = threading.BoundedSemaphore(concurrency)

    def acquire(self, *, rate_limit: bool = True) -> str | None:
        if rate_limit:
            with self.lock:
                now = self.clock()
                self.tokens = min(self.capacity * NANOSECONDS, self.tokens + max(0, now - self.updated) * self.refill)
                self.updated = now
                if self.tokens < NANOSECONDS:
                    return "rate_limited"
                self.tokens -= NANOSECONDS
        if not self.slots.acquire(blocking=False):
            return "busy"
        return None

    def release(self):
        self.slots.release()


class TrustedIngress:
    def __init__(self, engine):
        self.engine = engine
        self._lock = threading.Lock()
        self._rejections = deque(maxlen=MAX_REJECTION_RECORDS)
        self._seq = 0
        dummy = wire.Signer.from_seed(bytes.fromhex(wire.sha256_hex(b"ARKHEIA/ingress/dummy")))
        self._dummy = SigCheck(dummy.public_hex, dummy.sign_hex(DOMAIN_INGRESS), DOMAIN_INGRESS)
        # Quotas are allocated once from configured trust, never from untrusted
        # headers, subjects, IPs or actor keys. One shared actor-override bucket.
        roots = engine.custos_issuers | engine.sensors | engine.release_authorities
        self._quotas = {key: Admission(capacity=64, refill_per_second=16, concurrency=4) for key in roots}
        self._actor_quota = Admission(capacity=32, refill_per_second=4, concurrency=2)

    def _verify(self, checks: list[SigCheck], slots: int) -> list[bool]:
        plan = checks + [self._dummy] * (slots - len(checks))
        results = [wire.ed25519_verify(c.public_hex, c.sig_hex, c.message) for c in plan]
        return results[:len(checks)]

    def authenticate(self, path: str, raw: bytes) -> tuple[str | None, str | None]:
        """Return (trusted quota identity, None), or (None, internal reason).

        This is authentication only, not authorization. Expiry, replay, policy,
        header mismatch, scope, budget, quorum and overrides remain kernel
        decisions with unchanged authenticated-denial receipts and ticks.
        """
        p = self.engine.policy
        checks = []
        kind = None
        parsed = None
        reason = "OVERSIZE" if len(raw) > min(MAX_BODY_BYTES, p.max_body_bytes) else "STRUCT"
        try:
            if reason == "OVERSIZE":
                raise wire.Malformed()
            obj = wire.parse_body(raw)
            if path == MANDATE_EP:
                parsed = parse_mandate(obj, p)
                checks = [parsed.lease.check, *(h.check for h in parsed.hops), parsed.check]
            elif path == AEGIS_EP:
                kind = obj.get("type") if type(obj) is dict else None
                if kind == "OBSERVATION":
                    parsed = parse_observation(obj)
                    checks = [parsed.check]
                elif kind == "HUMAN_RELEASE":
                    parsed = parse_release(obj, p)
                    checks = [a.check for a in parsed.approvals]
                else:
                    raise wire.Malformed()
            else:
                raise wire.Malformed()
        except wire.Malformed:
            parsed = None
        results = self._verify(checks, 2 + p.max_delegation_depth if path == MANDATE_EP else p.max_approvals)
        if parsed is None:
            return None, reason
        if path == MANDATE_EP:
            m = parsed
            fails = []
            chain = (m.lease, *m.hops)
            if m.lease.grantor not in self.engine.custos_issuers:
                fails.append("LEASE_ISSUER_UNKNOWN")
            if not results[0]:
                fails.append("LEASE_SIG")
            if any(not ok for ok in results[1:-1]):
                fails.append("HOP_SIG")
            if not results[-1]:
                fails.append("REQUEST_SIG")
            if (any(h.grantor != parent.grantee or h.lease_id != m.lease.lease_id
                    for parent, h in zip(chain, chain[1:])) or m.actor != chain[-1].grantee):
                fails.append("CHAIN_LINK")
            if len({g.grantee for g in chain}) != len(chain):
                fails.append("CHAIN_CYCLE")
            if fails:
                return None, min(fails, key=_RANK.__getitem__)
            return m.lease.grantor, None
        if kind == "OBSERVATION":
            if parsed.sensor not in self.engine.sensors:
                return None, "SENSOR_UNKNOWN"
            return (parsed.sensor, None) if results[0] else (None, "SENSOR_SIG")
        # At least one real enrolled signer must attribute a release request.
        # Invalid or unknown approvals alone cannot consume authoritative ticks.
        roots = self.engine.custos_issuers | self.engine.sensors | self.engine.release_authorities
        for approval, ok in zip(parsed.approvals, results):
            if ok and approval.authority in roots:
                return approval.authority, None
            if ok and self.engine.is_enrolled_actor(approval.authority):
                return "actor-override", None
        return None, "APPROVAL_SIG" if any(a.authority in roots for a in parsed.approvals) else "AUTHORITY_UNKNOWN"

    def quota(self, identity: str) -> Admission:
        return self._quotas.get(identity, self._actor_quota)

    def audit_snapshot(self) -> tuple[int, list[dict]]:
        with self._lock:
            return self._seq, list(self._rejections)

    def reject(self, path: str, raw: bytes, reason: str) -> bytes:
        """No authoritative receipt, state fold, Lamport clock or disk append."""
        with self._lock:
            seq = self._seq
            self._seq = (seq + 1) % (1 << 64)
            audit = {
                "schema": "ARKHEIA/clearance/ingress-rejection/v1",
                "endpoint": path, "seq": seq, "request_hash": wire.sha256_hex(raw),
                "reason_digest": wire.hmac_hex(self.engine._audit_key,
                    DOMAIN_INGRESS + b"\x00" + reason.encode("ascii") + b"\x00" + str(seq).encode("ascii")),
            }
            audit["signature"] = {"algorithm": "Ed25519", "public_key_id": self.engine.public_key_id,
                "value": self.engine._signer.sign_hex(wire.signing_input(DOMAIN_INGRESS, audit, "signature"))}
            digest = wire.sha256_hex(wire.jcs(audit))
            self._rejections.append(audit)
            return opaque_rejection(digest)

    def rejection_records(self) -> list[dict]:
        """Privileged in-process audit hook only; deliberately no public route."""
        with self._lock:
            return list(self._rejections)


def decode_ingress_reason(record: dict, audit_key: bytes) -> str | None:
    for reason in REASONS:
        digest = wire.hmac_hex(audit_key, DOMAIN_INGRESS + b"\x00" + reason.encode("ascii")
                               + b"\x00" + str(record["seq"]).encode("ascii"))
        if wire.ct_equal(digest, record["reason_digest"]):
            return reason
    return None
