# Harmony Phase 2 scaffold

These additive, stateless endpoints do not store Vault content, authenticate callers,
execute code, or enforce promotion in another service. Deploy behind appropriate
access controls; callers must enforce a HOLD and must not treat a scan as proof
that content is safe or a receipt as execution authority.

Set `HARMONY_SIGNING_SEED_HEX` to a dedicated 32-byte Ed25519 seed as 64 lowercase
hex characters and `HARMONY_ENGINE_COMMIT_SHA` to the actual 40- or 64-character
lowercase hex deployment commit. Store the seed as a server-side secret, never in
source or client code. Do not reuse the DVE gateway's `ARKHEIA_SIGNING_SEED_HEX`
or a clearance key. Missing or invalid configuration returns HTTP 502/HOLD for
verify and seal; screening does not require a signer. The existing DVE gateway
remains independently configured and verify-only.

All POST bodies must be `application/json`, parsed using the shared DVE strict
JSON parser. Duplicate keys, floats (including exponent notation), unsafe
integers, invalid UTF-8, lone surrogates, and excessive nesting return 422/HOLD.
JSON objects need not arrive in sorted order: the shared RFC 8785 integer-only
serializer produces compact UTF-8 canonical bytes with UTF-16 lexical key order
before hashing. Fields named `score`, ending in `_score`, or ending in `_bps`
must contain an integer in 0–10000, not a boolean. Other integers are allowed
within the safe JSON integer range. Errors never echo submitted content.

* `POST /api/harmony/verify`: `{"baseline": <JSON>, "candidate": <JSON>}`.
  Returns `PASS` only when canonical bytes are identical, otherwise `HOLD`.
  The response includes `chk_` and `hrm_` IDs and both canonical SHA-256 hashes.
* `POST /api/harmony/vault/seal`: `{"content": <JSON>, "baseline_sha256": "<hex64>"}`.
  The baseline is SHA-256 of canonical JSON bytes (including JSON quotes for a
  string), not a raw-text hash. Returns a `prv_` ID, content hash, and drift
    flag; mismatch or a scanner finding is `HOLD`. The scanner checks strings and
    keys recursively in JSON content. Baselines must come from an independently
    trusted source; this endpoint does not establish prior authorship or custody.
* `POST /api/harmony/scratchpad/screen`: `{"content": "<text>"}`. Returns a
  `gov_` ID, `PASS`/`HOLD`, `promotion_allowed`, and finding categories without
  echoing the text. It recognizes the specified API-key prefixes, PEM private
  key headers, email addresses, US-style SSNs and phone numbers, and
  `http://localhost` URLs. This is a bounded pattern scan, not comprehensive
  secret/PII detection. The seal endpoint also scans submitted content, but no
  external Vault promotion system is integrated; a PASS remains advisory.

Verify and seal return a DVE `arkheia-receipt-1.0.0` schema receipt, signed using
the shared Ed25519 toolkit and independently checked before returning. Its
`input_digest` hashes the complete canonical request; `evidence_digests` bind
the compared hashes. `VERIFIED` maps to PASS; `TAMPERED` (drift) and `UNVERIFIED`
(scanner finding) map to HOLD. Each
receipt is an independent genesis record, not a persistent chain. Verify it
against a separately provisioned trusted Harmony public key using the DVE
receipt verifier; a public key supplied by the same response is not a trust
anchor. Signature absence, misconfiguration, or failed verification fails closed.
