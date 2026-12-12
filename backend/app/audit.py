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


def _hash(prev, org, seq, actor_label, action, entity_type, entity_id, reason, payload, created_iso):
    material = "|".join([prev, org, str(seq), actor_label, action, entity_type, entity_id,
                          reason, json.dumps(payload, sort_keys=True, default=str), created_iso])
    return hashlib.sha256(material.encode()).hexdigest()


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
    ev.event_hash = _hash(prev, org_id, ev.seq, ev.actor_label, action, entity_type,
                          str(entity_id), reason, payload, ts)
    return ev


def verify_chain(db, org_id) -> dict:
    events = db.execute(select(AuditEvent).where(AuditEvent.org_id == org_id)
                        .order_by(AuditEvent.seq)).scalars().all()
    prev = "0" * 64
    for i, ev in enumerate(events, start=1):
        if ev.seq != i:
            return {"ok": False, "reason": f"sequence gap at {i}", "checked": i - 1}
        if ev.prev_hash != prev:
            return {"ok": False, "reason": f"prev_hash mismatch at seq {ev.seq}", "checked": i - 1}
        ts = _canon_ts(ev.created_at)
        expect = _hash(ev.prev_hash, org_id, ev.seq, ev.actor_label, ev.action,
                       ev.entity_type, ev.entity_id, ev.reason, ev.payload or {}, ts)
        if expect != ev.event_hash:
            return {"ok": False, "reason": f"hash mismatch at seq {ev.seq}", "checked": i - 1}
        prev = ev.event_hash
    return {"ok": True, "reason": "chain intact", "checked": len(events)}
