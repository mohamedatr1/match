# AUDIT_DESIGN.md

Every significant action appends an `AuditEvent`: sequence number per organization, actor_id + actor_label, correlation_id, action, entity type/id, reason, payload, timestamp, `prev_hash`, and `event_hash`.

## Hash schemes (v2 current, v1 legacy-verified)

- **v2 (current):** `SHA-256("v2" | prev_hash | org | seq | actor_id | actor_label | correlation_id | action | entity_type | entity_id | reason | canonical-json(payload) | canonical-utc-timestamp)` — every attribution field is inside the signed material, so tampering with `actor_id` or `correlation_id` alone breaks verification (regression-tested).
- **v1 (legacy, verify-only):** the original scheme without actor_id/correlation_id. Chains containing pre-v2 events still verify: verification tries v2 first, then v1 per event, and reports the split (`hash_versions`). Honest residual: v1-era events cannot detect actor_id/correlation_id-only edits — that is precisely why periodic external anchoring (below) matters for history predating v2. New events are always v2; no migration rewrites historical hashes (anchors recorded earlier remain valid because the head hash they pin is still the v1/v2 hash stored on the row).

Verification (`GET /api/v1/audit/verify`, `audit.verify_chain`) recomputes the full chain and reports the first mismatch, sequence gaps (deletions), and prev-hash breaks. Concurrency: PostgreSQL per-org advisory lock + `UNIQUE(org_id, seq)` + savepoint retry loop.

## External anchoring
`POST /api/v1/audit/anchor` (admins) appends a hash-chained anchor record (seq, head hash, prev anchor hash) to an independent append-only file (`AUDIT_ANCHOR_FILE`); `GET /api/v1/audit/anchors` verifies the anchor chain and checks each anchored head against the DB event at that seq. Anchoring bounds history-rewrite risk to events after the last anchor. Point `AUDIT_ANCHOR_FILE` at WORM/object-lock storage for stronger guarantees.

**Honest limits:** this is application-level tamper evidence, not legal immutability. A privileged database administrator can rewrite history and recompute the chain; anchors in independent storage detect rewrites only up to the last anchored head. Timestamp canonicalization normalizes naive (SQLite) and aware (PostgreSQL) datetimes to UTC ISO text so hashes verify identically across drivers.
