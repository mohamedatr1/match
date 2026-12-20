import hashlib, json, uuid
from contextvars import ContextVar
from datetime import datetime, timezone
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError, OperationalError
from .models import AuditEvent, uid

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


def _row_created_at(db):
    """Storage-form timestamp: aware UTC on PostgreSQL (timestamptz round-trip),
    naive UTC on SQLite (naive round-trip). _canon_ts() yields the same ISO text
    from both the object we build now and the row read back later."""
    n = datetime.now(timezone.utc)
    try:
        if db.bind is not None and db.bind.dialect.name == "sqlite":
            return n.replace(tzinfo=None)
    except Exception:
        pass
    return n


def _last_event(db, org_id):
    """Single-statement read of (last seq, last hash) — one query so seq and
    prev hash are always from the same snapshot."""
    row = db.execute(
        select(AuditEvent.seq, AuditEvent.event_hash)
        .where(AuditEvent.org_id == org_id)
        .order_by(AuditEvent.seq.desc()).limit(1)
    ).first()
    if not row:
        return 0, "0" * 64
    return int(row[0]), (row[1] or "0" * 64)


def append_audit(db, org_id, actor_id, actor_label, action, entity_type="", entity_id="",
                 reason="", payload=None, correlation_id=None):
    """Append one link to the per-org hash chain.

    The row is inserted COMPLETE (seq, prev_hash, event_hash, created_at) in a
    single INSERT — never an INSERT followed by a hash UPDATE — so no reader or
    racing writer can ever observe a half-built link. Concurrency:
      * PostgreSQL: transaction-scoped advisory lock per org serializes appends;
        the INSERT runs inside a SAVEPOINT so a unique(seq) race can be retried
        without discarding the caller's pending changes.
      * SQLite (dev/test): pysqlite's legacy transaction handling makes
        SAVEPOINT/RELEASE commit prematurely, so no savepoint is used: a Core
        INSERT that hits UNIQUE(org_id, seq) aborts only that statement, the
        transaction stays usable, and the loop recomputes seq/prev and retries.
    Callers commit the surrounding transaction as usual."""
    payload = payload or {}
    if correlation_id is None:
        correlation_id = correlation_id_var.get()
    corr = correlation_id or str(uuid.uuid4())
    label = actor_label or "system"
    is_pg = db.bind is not None and db.bind.dialect.name == "postgresql"
    if is_pg:
        # serialize chain appends per org (released automatically at commit/rollback)
        db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": f"match-audit-{org_id}"})
    ev = None
    for _attempt in range(25):
        last_seq, prev = _last_event(db, org_id)
        seq = last_seq + 1
        created = _row_created_at(db)
        ts = _canon_ts(created)
        h = _hash_current(prev, org_id, seq, actor_id, label, corr, action, entity_type,
                          str(entity_id), reason, payload, ts)
        ev_id = uid()
        values = dict(id=ev_id, org_id=org_id, seq=seq, actor_id=actor_id, actor_label=label,
                      action=action, entity_type=entity_type, entity_id=str(entity_id),
                      reason=reason, correlation_id=corr, prev_hash=prev, event_hash=h,
                      payload=payload, created_at=created)
        ev = AuditEvent(**values)
        stmt = AuditEvent.__table__.insert().values(**values)
        try:
            if is_pg:
                with db.begin_nested():
                    db.execute(stmt)
            else:
                db.execute(stmt)
            return ev
        except (IntegrityError, OperationalError):
            import time as _time
            ev = None
            if is_pg:
                # the savepoint context rolled back the failed INSERT; outer txn intact
                db.expire_all()
            _time.sleep(0.02 * (_attempt + 1))
            continue
        except Exception:
            raise
    raise RuntimeError("could not append audit event after retries (seq contention)")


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
