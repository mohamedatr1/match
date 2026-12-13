"""External queue transport (Redis lists) for durable job execution.

The `jobs` DB table remains the authoritative state (status/attempts/leases);
Redis is only the wake-up transport: enqueue pushes the job id, workers
BRPOPLPUSH to a processing list and ACK on completion. If Redis is unset or
unreachable, workers fall back to DB polling (claim_next_job) — no job is lost
because the DB row is the source of truth.
"""
from __future__ import annotations
import logging, os

logger = logging.getLogger("match.queue")
QUEUE_KEY = "match:jobs:queue"
PROCESSING_KEY = "match:jobs:processing"
DELAYED_KEY = "match:jobs:delayed"


class RedisJobQueue:
    def __init__(self, url: str | None = None, client=None):
        if client is not None:
            self.client = client
        else:
            import redis
            # protocol=2: RESP3 HELLO handshake is rejected by Redis < 6.
            self.client = redis.Redis.from_url(url or os.environ["REDIS_URL"], decode_responses=True, protocol=2)

    def enqueue(self, job_id: str) -> None:
        self.client.lpush(QUEUE_KEY, job_id)

    def dequeue(self, timeout: int = 5) -> str | None:
        # BRPOPLPUSH is available in redis-py 5+ as brpoplpush; fall back gracefully.
        try:
            result = self.client.brpoplpush(QUEUE_KEY, PROCESSING_KEY, timeout=timeout)
        except AttributeError:
            result = self.client.rpoplpush(QUEUE_KEY, PROCESSING_KEY)
        return result

    def ack(self, job_id: str) -> None:
        self.client.lrem(PROCESSING_KEY, 1, job_id)

    def delay(self, job_id: str, delay_seconds: float) -> None:
        """Park a wake-up in the delayed set instead of discarding it: the job
        is not eligible right now (future available_at / org limit / claimed),
        but its wake-up must not be lost. DB `available_at` stays authoritative:
        promotion only re-offers the id; the DB claim re-checks eligibility."""
        import time as _time
        self.client.zadd(DELAYED_KEY, {job_id: _time.time() + delay_seconds})

    def promote_due(self) -> list[str]:
        import time as _time
        due = self.client.zrangebyscore(DELAYED_KEY, "-inf", _time.time())
        moved = []
        for job_id in due:
            self.client.zrem(DELAYED_KEY, job_id)
            self.client.lpush(QUEUE_KEY, job_id)
            moved.append(job_id)
        return moved

    def depth(self) -> int:
        return int(self.client.llen(QUEUE_KEY))


def enqueue_job(job_id: str) -> bool:
    """Best-effort Redis enqueue (DB row + worker DB-poll remain the safety net)."""
    url = os.environ.get("REDIS_URL")
    if not url:
        return False
    try:
        RedisJobQueue(url).enqueue(job_id)
        return True
    except Exception as e:
        logger.warning("redis enqueue failed for job %s (DB polling fallback): %s", job_id, e)
        return False
