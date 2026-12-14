import hashlib, json, uuid
from contextvars import ContextVar
from datetime import timezone
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError, OperationalError
from .models import AuditEvent

# Set by HTTP middleware per request; append_audit picks it up so every audit
# row for a request shares the caller's X-Request-ID correlation id.
correlation_id_var: ContextVar[str | None] = ContextVar("match_correlation_id", default=None)


def _canon_ts(dt) -> str:
    """Canonical timestamp text independent of DB driver tz handling (SQLite
    returns naive datetimes, Postgres aware): normalize naive to UTC."""
    if dt is None:
        return ""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()


HASH_VERSION_V1 = "v1"
HASH_VERSION_V2 = "v2"
CURRENT_HASH_VERSION = HASH_VERSION_V2


def _hash_v1(prev, org, seq, actor_label, action, entity_type, entity_id, reason, payload, created_iso):
    material = "|".join([prev, org, str(seq), actor_label, action, entity_type, entity_id,
                          reason, json.dumps(payload, sort_keys=True, default=str), created_iso])
    return hashlib.sha256(material.encode()).hexdigest()


def _hash_v2(prev, org, seq, actor_id, actor_label, correlation_id, action, entity_type, entity_id,
             reason, payload, created_iso):
    """v2 binds EVERY attribution field: actor_id and correlation_id are inside
    the signed material (v1 omitted them, so tampering with those columns alone
    was undetectable). Version-prefixed so verification can distinguish schemes."""
    material = "|".join([HASH_VERSION_V2, prev, org, str(seq), str(actor_id or ""), actor_label,
                          str(correlation_id or ""), action, entity_type, entity_id,
                          reason, json.dumps(payload, sort_keys=True, default=str), created_iso])
    return hashlib.sha256(material.encode()).hexdigest()


def _hash_current(*args, **kwargs):
    return _hash_v2(*args, **kwargs)


def append_audit(db, org_id, actor_id, actor_label, action, entity_type="", entity_id="",
                 reason="", payload=None, correlation_id=None):
    payload = payload or {}
    if correlation_id is None:
        correlation_id = correlation_id_var.get()
    # Serialize chain appends per org on PostgreSQL (transaction-scoped advisory
    # lock) so concurrent requests cannot fork the hash chain or duplicate seq.
    # SQLite is single-writer and protected by the transaction itself.
    try:
        if db.bind is not None and db.bind.dialect.name == "postgresql":
            db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": f"match-audit-{org_id}"})
    except Exception:
        pass
    ev = None
    prev = "0" * 64
    # Retry on seq collisions (concurrent appends on SQLite / raced writers):
    # UNIQUE(org_id, seq) in the DB is the ultimate guard; each retry recomputes.
    for _attempt in range(10):
        last_seq = db.execute(select(func.max(AuditEvent.seq)).where(AuditEvent.org_id == org_id)).scalar() or 0
        prev = db.execute(
            select(AuditEvent.event_hash).where(AuditEvent.org_id == org_id).order_by(AuditEvent.seq.desc())
        ).scalars().first() or "0" * 64
        ev = AuditEvent(org_id=org_id, seq=int(last_seq) + 1, actor_id=actor_id,
                        actor_label=actor_label or "system", action=action,
                        entity_type=entity_type, entity_id=str(entity_id), reason=reason,
                        correlation_id=correlation_id or str(uuid.uuid4()),
                        prev_hash=prev, event_hash="", payload=payload)
        try:
            with db.begin_nested():
                db.add(ev)
                db.flush()
            break
        except (IntegrityError, OperationalError):
            import time as _time
            try:
                db.rollback()
            except Exception:
                pass
            db.expire_all()
            ev = None
            _time.sleep(0.05 * (_attempt + 1))
            continue
    if ev is None:
        raise RuntimeError("could not append audit event after retries (seq contention)")
    ts = _canon_ts(ev.created_at)
    ev.event_hash = _hash_current(prev, org_id, ev.seq, actor_id, ev.actor_label, ev.correlation_id,
                                  action, entity_type, str(entity_id), reason, payload, ts)
    return ev


def verify_chain(db, org_id) -> dict:
    """Verify the chain. Accepts both hash schemes so historical (v1) logs and
    anchors remain verifiable after the v2 rollout; reports the split. A tamper
    of actor_id/correlation_id is detected wherever it occurs on v2 events.
    Note honestly: v1 events cannot detect actor_id/correlation_id-only edits —
    that residual gap for pre-v2 history is why anchors (head hashes recorded
    externally at anchor time) matter."""
    events = db.execute(select(AuditEvent).where(AuditEvent.org_id == org_id)
                        .order_by(AuditEvent.seq)).scalars().all()
    prev = "0" * 64
    v1_count = v2_count = 0
    for i, ev in enumerate(events, start=1):
        if ev.seq != i:
            return {"ok": False, "reason": f"sequence gap at {i}", "checked": i - 1}
        if ev.prev_hash != prev:
            return {"ok": False, "reason": f"prev_hash mismatch at seq {ev.seq}", "checked": i - 1}
        ts = _canon_ts(ev.created_at)
        expect_v2 = _hash_v2(ev.prev_hash, org_id, ev.seq, ev.actor_id, ev.actor_label,
                             ev.correlation_id, ev.action, ev.entity_type, ev.entity_id,
                             ev.reason, ev.payload or {}, ts)
        if expect_v2 == ev.event_hash:
            v2_count += 1
            prev = ev.event_hash
            continue
        expect_v1 = _hash_v1(ev.prev_hash, org_id, ev.seq, ev.actor_label, ev.action,
                             ev.entity_type, ev.entity_id, ev.reason, ev.payload or {}, ts)
        if expect_v1 == ev.event_hash:
            v1_count += 1
            prev = ev.event_hash
            continue
        return {"ok": False, "reason": f"hash mismatch at seq {ev.seq}", "checked": i - 1,
                "hash_versions": {"v1": v1_count, "v2": v2_count}}
    return {"ok": True, "reason": "chain intact", "checked": len(events),
            "hash_versions": {"v1_legacy": v1_count, "v2": v2_count}}
