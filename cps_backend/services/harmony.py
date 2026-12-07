"""Stateless Harmony checks using the existing DVE receipt primitives."""
from __future__ import annotations

import os
import re
from typing import Any

from arkheia_receipt import (
    GENESIS_HASH,
    CanonicalizationError,
    Keyring,
    ReceiptError,
    ReceiptKeyError,
    build_verdict_payload,
    canonical_bytes,
    digest_bytes,
    format_timestamp,
    sign_receipt,
    signing_key_from_seed_hex,
    verify_receipt,
)
from arkheia_receipt.receipt import utc_now

_COMMIT = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
_HASH = re.compile(r"[0-9a-f]{64}\Z")
_SCANNERS = {
    "API_KEY": re.compile(r"sk_live_|sk_test_|whsec_|ghp_|AKIA"),
    "PRIVATE_KEY": re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----"),
    "EMAIL": re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
    "SSN": re.compile(r"(?<!\d)\d{3}-\d{2}-\d{4}(?!\d)"),
    "PHONE": re.compile(r"(?<!\w)(?:\+?1[ .-]?)?(?:\(\d{3}\)|\d{3})[ .-]\d{3}[ .-]\d{4}(?!\d)"),
    "LOCALHOST": re.compile(r"http://localhost(?![A-Za-z0-9._-])", re.IGNORECASE),
}


class InvalidPayload(ValueError):
    pass


class SignerUnavailable(RuntimeError):
    pass


def _check_scores(value: Any) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "score" or key.endswith(("_score", "_bps")):
                if type(item) is not int or not 0 <= item <= 10000:
                    raise InvalidPayload("invalid score")
            _check_scores(item)
    elif isinstance(value, list):
        for item in value:
            _check_scores(item)


def _digest(value: Any) -> str:
    _check_scores(value)
    try:
        return digest_bytes(canonical_bytes(value))
    except CanonicalizationError as exc:
        raise InvalidPayload("invalid canonical payload") from exc


def _receipt(input_digest: str, evidence: list[str], verdict: str, reasons: list[str], rule: str) -> dict:
    seed = os.environ.get("HARMONY_SIGNING_SEED_HEX", "")
    commit = os.environ.get("HARMONY_ENGINE_COMMIT_SHA", "")
    if not seed or not _COMMIT.fullmatch(commit):
        raise SignerUnavailable("signer not configured")
    try:
        key = signing_key_from_seed_hex(seed)
        receipt = sign_receipt(
            key,
            engine_id="harmony",
            commit_sha=commit,
            wrapper_domain="provenancecheck",
            timestamp_utc=format_timestamp(utc_now()),
            sequence=0,
            input_digest=input_digest,
            verdict_payload=build_verdict_payload(
                verdict=verdict,
                rule_set={"id": rule, "version": "1.0.0"},
                reason_codes=reasons,
                evidence_digests=set(evidence),
            ),
            prev_receipt_hash=GENESIS_HASH,
        )
        keyring = Keyring({"keys": [{
            "algorithm": "Ed25519", "public_key_id": key.public_key_id,
            "public_key_hex": key.public_key_hex, "status": "active",
        }]})
        if not verify_receipt(receipt, keyring)["valid"]:
            raise SignerUnavailable("receipt verification failed")
        return receipt
    except (ReceiptKeyError, ReceiptError, CanonicalizationError) as exc:
        raise SignerUnavailable("signer unavailable") from exc


def verify(doc: dict) -> dict:
    if set(doc) != {"baseline", "candidate"}:
        raise InvalidPayload("invalid fields")
    baseline = _digest(doc["baseline"])
    candidate = _digest(doc["candidate"])
    # Compare canonical bytes, not just their hashes.
    passed = canonical_bytes(doc["baseline"]) == canonical_bytes(doc["candidate"])
    request_hash = _digest(doc)
    receipt = _receipt(
        request_hash, [baseline, candidate], "VERIFIED" if passed else "TAMPERED",
        ["MATCH" if passed else "DRIFT"], "harmony.verify",
    )
    return {
        "status": "PASS" if passed else "HOLD",
        "check_id": "chk_" + request_hash,
        "harmony_id": "hrm_" + request_hash,
        "baseline_sha256": baseline,
        "candidate_sha256": candidate,
        "receipt": receipt,
    }


def seal(doc: dict) -> dict:
    if set(doc) != {"content", "baseline_sha256"}:
        raise InvalidPayload("invalid fields")
    baseline = doc["baseline_sha256"]
    if not isinstance(baseline, str) or not _HASH.fullmatch(baseline):
        raise InvalidPayload("invalid baseline hash")
    content_hash = _digest(doc["content"])
    request_hash = _digest(doc)
    drift = baseline != content_hash
    findings = sorted(_scan(doc["content"]))
    passed = not drift and not findings
    reasons = (["DRIFT"] if drift else []) + findings
    receipt = _receipt(
        request_hash, [baseline, content_hash],
        "TAMPERED" if drift else "UNVERIFIED" if findings else "VERIFIED",
        reasons or ["MATCH"], "harmony.vault",
    )
    return {
        "status": "PASS" if passed else "HOLD",
        "provenance_id": "prv_" + request_hash,
        "content_sha256": content_hash,
        "baseline_sha256": baseline,
        "drift": drift,
        "findings": findings,
        "receipt": receipt,
    }


def _scan(value: Any) -> set[str]:
    if isinstance(value, str):
        return {name for name, pattern in _SCANNERS.items() if pattern.search(value)}
    findings: set[str] = set()
    if isinstance(value, list):
        for item in value:
            findings.update(_scan(item))
    elif isinstance(value, dict):
        for key, item in value.items():
            findings.update(_scan(key))
            findings.update(_scan(item))
    return findings


def screen(doc: dict) -> dict:
    if set(doc) != {"content"} or not isinstance(doc["content"], str):
        raise InvalidPayload("invalid fields")
    request_hash = _digest(doc)
    findings = sorted(_scan(doc["content"]))
    return {
        "status": "HOLD" if findings else "PASS",
        "governance_id": "gov_" + request_hash,
        "promotion_allowed": not findings,
        "findings": findings,
    }
