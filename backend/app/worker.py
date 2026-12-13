"""Durable PostgreSQL-backed worker for reconciliation jobs.

Run standalone:  python -m app.worker [--once] [--worker-id ID] [--poll-seconds N]
Also importable for tests: claim_next_job(db, worker_id), process_next(worker_id).

Semantics:
- Jobs are rows in `jobs` (QUEUED -> CLAIMED -> COMPLETED | QUEUED(backoff) | DEAD).
- Claiming is an atomic compare-and-swap UPDATE (status QUEUED -> CLAIMED) with a
  lease; a heartbeat thread extends the lease while executing.
- Expired CLAIMED leases are reclaimable (crash recovery).
- Attempts increment on claim; failures reschedule with exponential backoff
  until max_attempts, then DEAD (run marked FAILED).
- Idempotent: a job whose run is already COMPLETED is marked COMPLETED without
  re-executing — duplicate delivery never creates duplicate match groups.
- Tenant concurrency: at most PER_ORG_CONCURRENCY claimed jobs per organization.
"""
from __future__ import annotations
import argparse, logging, os, threading, time, uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import case, func, select, update
from sqlalchemy.exc import OperationalError

from .audit import append_audit
from .database import SessionLocal
from .engine import run_reconciliation
from .models import Job, MatchGroup, NormalizedTransaction, ReconciliationRun, ReconciliationRule

logger = logging.getLogger("match.worker")
PER_ORG_CONCURRENCY = int(os.environ.get("WORKER_PER_ORG_CONCURRENCY", "2"))
LEASE_SECONDS = int(os.environ.get("WORKER_LEASE_SECONDS", "120"))


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _db_now(db=None) -> datetime:
    """Lease timestamps: aware on PostgreSQL (DB-time comparisons), naive UTC
    on SQLite (SQLAlchemy's evaluator would otherwise compare aware bounds
    against naive stored values and raise TypeError)."""
    n = _now()
    try:
        if db is not None and db.bind is not None and db.bind.dialect.name == "sqlite":
            return n.replace(tzinfo=None)
    except Exception:
        pass
    return n


class StaleFencingError(RuntimeError):
    """Raised when a worker's fencing generation no longer owns the job."""


def claim_next_job(db, worker_id: str, lease_seconds: int = LEASE_SECONDS) -> Job | None:
    # Retry transient DB lock contention (SQLite dev; PG row locks serialize
    # instead) so concurrent claimers converge instead of erroring.
    for attempt in range(6):
        try:
            return _claim_next_job_once(db, worker_id, lease_seconds=lease_seconds)
        except OperationalError:
            db.rollback()
            time.sleep(0.1 * (attempt + 1))
    return None


def _is_pg(db) -> bool:
    return db is not None and db.bind is not None and db.bind.dialect.name == "postgresql"


def _time_expr(db):
    """Authoritative current-time expression for lease/scheduling decisions.

    PostgreSQL: the DATABASE clock (`func.now()`), so multi-host workers never
    depend on skewed application clocks. SQLite (dev): naive app UTC, which is
    also what its stored naive timestamps compare against."""
    if _is_pg(db):
        return func.now()
    return _db_now(db)


def _claimable_condition(db):
    """Eligibility predicate, evaluated by the DATABASE at UPDATE time:
    QUEUED with available_at arrived (or NULL), or CLAIMED with a genuinely
    expired lease — all compared against database time on PostgreSQL."""
    from sqlalchemy import or_, and_
    t = _time_expr(db)
    return or_(
        and_(Job.status == "QUEUED", (Job.available_at.is_(None)) | (Job.available_at <= t)),
        and_(Job.status == "CLAIMED", Job.lease_expires_at.is_not(None), Job.lease_expires_at < t),
    )


def _attempt_claim(db, cand: Job, worker_id: str, lease_seconds: int) -> Job | None:
    """THE authoritative claim operation (both DB polling and Redis paths).

    Serializes per-organization claims (PostgreSQL: FOR UPDATE on the
    organizations row, then FOR UPDATE on the job row; SQLite: writer
    serialization + refresh), then decides reclaim-vs-new-slot and enforces
    the org concurrency ceiling from the FRESH locked row state — never from
    the possibly-stale candidate pre-read, whose status may have changed
    (e.g. CLAIMED→QUEUED by a failure write) between enumeration and lock
    acquisition. Eligibility is finally re-checked inside the CAS UPDATE
    itself, and every successful claim increments the fencing generation."""
    from .models import Organization
    job_id = cand.id
    is_pg = _is_pg(db)
    if is_pg:
        db.execute(select(Organization.id).where(Organization.id == cand.org_id).with_for_update())
        fresh = db.execute(select(Job).where(Job.id == job_id).with_for_update()).scalar_one_or_none()
    else:
        db.expire_all()
        fresh = db.get(Job, job_id)
    if fresh is None:
        db.rollback()
        return None
    t = _time_expr(db)
    if fresh.status != "CLAIMED":  # expired-lease reclaim does not consume a new slot
        claimed_count = db.execute(
            select(func.count()).select_from(Job).where(
                Job.org_id == fresh.org_id, Job.status == "CLAIMED",
                (Job.lease_expires_at.is_(None)) | (Job.lease_expires_at > t))).scalar()
        if claimed_count >= PER_ORG_CONCURRENCY:
            db.rollback()
            return None
    res = db.execute(
        update(Job).where(Job.id == job_id, _claimable_condition(db))
        .values(status="CLAIMED", claimed_by=worker_id,
                lease_expires_at=t + timedelta(seconds=lease_seconds),
                attempts=Job.attempts + 1,
                fencing_generation=Job.fencing_generation + 1,
                last_heartbeat_at=t, updated_at=t))
    if res.rowcount != 1:
        db.rollback()
        return None
    db.commit()
    db.expire_all()
    return db.get(Job, job_id)


def _claim_next_job_once(db, worker_id: str, lease_seconds: int = LEASE_SECONDS) -> Job | None:
    candidates = db.execute(
        select(Job).where(_claimable_condition(db)).order_by(Job.created_at).limit(50)).scalars().all()
    for cand in candidates:
        job = _attempt_claim(db, cand, worker_id, lease_seconds)
        if job is not None:
            return job
    return None


def _heartbeat(job_id: str, worker_id: str, generation: int, stop: threading.Event,
               lease_seconds: int, lost: threading.Event | None = None,
               interval_seconds: float | None = None):
    interval = interval_seconds if interval_seconds is not None else max(5, lease_seconds // 4)
    while not stop.wait(interval):
        db = SessionLocal()
        try:
            t = _time_expr(db)
            res = db.execute(update(Job).where(Job.id == job_id, Job.claimed_by == worker_id,
                                               Job.fencing_generation == generation,
                                               Job.status == "CLAIMED")
                             .values(lease_expires_at=t + timedelta(seconds=lease_seconds),
                                     last_heartbeat_at=t))
            db.commit()
            if res.rowcount != 1 and lost is not None:
                lost.set()  # fenced out: a stale heartbeat must never revive this generation
                return
        except Exception:
            db.rollback()
        finally:
            db.close()


def _fail_job(db, job_id: str, generation: int, worker_id: str, exc: Exception) -> bool:
    """CAS failure write by fencing generation. Returns False (no-op) for stale workers."""
    job = db.get(Job, job_id)
    if job is None:
        return False
    t = _time_expr(db)  # database time on PostgreSQL; app UTC on SQLite
    if job.attempts >= job.max_attempts:
        values = {"status": "DEAD", "last_error": str(exc)[:2000], "claimed_by": None,
                  "lease_expires_at": None, "updated_at": t}
    else:
        backoff = min(300, (2 ** job.attempts) * 15)
        values = {"status": "QUEUED", "last_error": str(exc)[:2000], "claimed_by": None,
                  "lease_expires_at": None, "available_at": t + timedelta(seconds=backoff),
                  "updated_at": t}
    res = db.execute(update(Job).where(Job.id == job_id, Job.fencing_generation == generation,
                                       Job.claimed_by == worker_id, Job.status == "CLAIMED")
                     .values(**values))
    if res.rowcount != 1:
        db.rollback()
        logger.error("stale worker %s fenced out of job %s failure write (gen %s)", worker_id, job_id, generation)
        return False
    if values["status"] == "DEAD":
        run = db.get(ReconciliationRun, job.run_id)
        if run and run.status not in ("COMPLETED", "FINALIZED"):
            run.status = "FAILED"
            run.control_totals = {"error": f"worker exhausted retries: {exc}"}
    db.commit()
    logger.error("job %s failed (attempt %s): %s", job_id, job.attempts, exc)
    return True


def _complete_job_cas(db, job: Job) -> None:
    """Fenced completion write. Raises StaleFencingError (caller rolls back the
    WHOLE execution transaction, engine writes included) if this worker's
    generation no longer owns the job."""
    res = db.execute(update(Job).where(Job.id == job.id,
                                       Job.fencing_generation == job.fencing_generation,
                                       Job.claimed_by == job.claimed_by,
                                       Job.status == "CLAIMED")
                     .values(status="COMPLETED", completed_at=_time_expr(db), updated_at=_time_expr(db),
                             claimed_by=None, lease_expires_at=None))
    if res.rowcount != 1:
        db.rollback()
        raise StaleFencingError(
            f"worker generation {job.fencing_generation} fenced out of job {job.id}")


def process_job(db, job: Job) -> None:
    """Execute one claimed job inside the caller's session/transaction.

    All engine writes and the job completion commit atomically; the completion
    is a fencing CAS — a stale worker rolls back everything it wrote."""
    generation = int(job.fencing_generation or 0)
    owner = job.claimed_by
    run = db.get(ReconciliationRun, job.run_id)
    if run is None:
        raise RuntimeError(f"run {job.run_id} not found")
    if run.status in ("COMPLETED", "FINALIZED"):
        _complete_job_cas(db, job)  # idempotent completion, still fenced
        db.commit()
        return
    rule = db.get(ReconciliationRule, run.rule_id)
    if rule is None:
        raise RuntimeError(f"rule {run.rule_id} not found")
    left = [t for t in (db.get(NormalizedTransaction, tid) for tid in (run.left_txn_ids or [])) if t]
    right = [t for t in (db.get(NormalizedTransaction, tid) for tid in (run.right_txn_ids or [])) if t]
    totals = run_reconciliation(db, run, left, right, rule.config or {})
    run.status = "COMPLETED"
    append_audit(db, run.org_id, run.created_by, "worker", "run.completed", "reconciliation_run", run.id,
                 payload={"control_totals": totals, "job_id": job.id, "attempt": job.attempts,
                          "fencing_generation": generation})
    _complete_job_cas(db, job)
    db.commit()


def claim_specific_job(db, job_id: str, worker_id: str, lease_seconds: int = LEASE_SECONDS) -> Job | None:
    """Claim one specific job through the SAME authoritative operation as DB
    polling (available_at, lease expiry, org quota, fencing) — Redis is only
    a wake-up transport and must never bypass eligibility."""
    for attempt in range(6):
        try:
            cand = db.get(Job, job_id)
            if cand is None:
                return None
            return _attempt_claim(db, cand, worker_id, lease_seconds)
        except OperationalError:
            db.rollback()
            time.sleep(0.1 * (attempt + 1))
    return None


def _run_claimed(db, job: Job, worker_id: str, lease_seconds: int) -> None:
    stop = threading.Event()
    lost = threading.Event()
    generation = int(job.fencing_generation or 0)
    hb = threading.Thread(target=_heartbeat,
                          args=(job.id, worker_id, generation, stop, lease_seconds, lost), daemon=True)
    hb.start()
    try:
        process_job(db, job)
    except StaleFencingError as e:
        # Already rolled back by _complete_job_cas. Never write failure state:
        # the newer owner's result stands.
        logger.error("stale worker discarded: %s", e)
    except Exception as e:
        db.rollback()
        db.expire_all()
        _fail_job(db, job.id, generation, worker_id, e)
    finally:
        stop.set()


def process_next(worker_id: str | None = None, lease_seconds: int = LEASE_SECONDS, queue=None) -> bool:
    worker_id = worker_id or f"worker-{uuid.uuid4().hex[:8]}"
    db = SessionLocal()
    try:
        if queue is not None:
            try:
                queue.promote_due()
            except Exception as e:
                logger.warning("redis promote_due failed: %s", e)
            job_id = queue.dequeue(timeout=1)
            if job_id:
                row = db.get(Job, job_id)
                if row is None or row.status in ("COMPLETED", "DEAD", "FAILED", "CANCELLED"):
                    queue.ack(job_id)  # terminal/unknown: duplicate wake-up safely discarded
                    return True
                job = claim_specific_job(db, job_id, worker_id, lease_seconds=lease_seconds)
                if job is None:
                    # Not eligible right now (future available_at / org limit /
                    # claimed by another worker): delayed-requeue the wake-up —
                    # never ack-discard it, never execute early. DB stays
                    # authoritative; promotion only re-offers the id later.
                    queue.delay(job_id, 5)
                    queue.ack(job_id)
                    return True
                _run_claimed(db, job, worker_id, lease_seconds)
                queue.ack(job_id)
                return True
        job = claim_next_job(db, worker_id, lease_seconds=lease_seconds)
        if job is None:
            return False
        _run_claimed(db, job, worker_id, lease_seconds)
        return True
    finally:
        db.close()


def main() -> None:
    ap = argparse.ArgumentParser(description="Match durable worker")
    ap.add_argument("--once", action="store_true", help="process at most one job and exit")
    ap.add_argument("--worker-id", default=None)
    ap.add_argument("--poll-seconds", type=float, default=2.0)
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    worker_id = args.worker_id or f"worker-{uuid.uuid4().hex[:8]}"
    queue = None
    if os.environ.get("REDIS_URL"):
        try:
            from .queue import RedisJobQueue
            queue = RedisJobQueue()
            logger.info("redis transport enabled (%s)", os.environ["REDIS_URL"].split("@")[-1])
        except Exception as e:
            logger.warning("redis unavailable (%s); falling back to DB polling", e)
    logger.info("worker %s starting (per-org concurrency=%s, lease=%ss)", worker_id, PER_ORG_CONCURRENCY, LEASE_SECONDS)
    try:
        while True:
            did = process_next(worker_id, queue=queue)
            if args.once:
                logger.info("processed=%s", did)
                break
            if not did:
                time.sleep(args.poll_seconds)
    except KeyboardInterrupt:
        logger.info("worker %s shutting down gracefully (current job, if any, finishes via heartbeat lease expiry/reclaim)", worker_id)


if __name__ == "__main__":
    main()
