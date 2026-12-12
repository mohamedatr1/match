# AUDIT_DESIGN.md

Every significant action appends an `AuditEvent`: sequence number per organization, actor (id + label), action, entity type/id, reason, correlation id, payload, timestamp, `prev_hash`, and `event_hash = SHA-256(prev|org|seq|actor|action|entity|reason|payload|canonical-utc-timestamp)`.

Verification (`GET /api/v1/audit/verify`, and `audit.verify_chain`) recomputes the full chain and reports the first mismatch. Tampering with a stored row is detected (tested).

**Honest limits:** this is application-level tamper evidence. A privileged database administrator (or anyone with storage write access) can rewrite history and recompute the chain. For stronger guarantees, anchor the head hash periodically to an external system (e.g., signed export to WORM/object-lock storage) — recommended before regulated production use. The audit table is therefore *not* claimed legally immutable.

Timestamp canonicalization normalizes naive (SQLite) and aware (PostgreSQL) datetimes to UTC ISO text so hashes verify identically across drivers.
