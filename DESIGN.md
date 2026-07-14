# DESIGN.md — Rate-Limited Async Job Queue

## Requirements recap
- Provider limit: 200 emails/minute.
- Burst: up to 2,000 requests in <10 seconds during flash sales.
- Must not lose jobs if a worker crashes mid-run.
- Must retry failures with backoff, and dead-letter permanent failures.

## Architecture choice: Celery + Redis

| Option | Trade-off |
|---|---|
| **Celery + Redis** (chosen) | Mature retry/backoff/ack semantics out of the box (`acks_late`, `max_retries`, `retry_backoff`). Redis as broker is simple to operate and doubles as the store for our custom rate limiter — no second infra dependency. Downside: Redis-as-broker has weaker delivery guarantees than RabbitMQ (no real ack-based redelivery protocol at the broker level — Celery layers this on top), so very large-scale or exactly-once-critical systems sometimes prefer RabbitMQ. For this workload (2,000 bursts, 200/min steady state) Redis is comfortably sufficient and simpler to run locally and in CI. |
| **Django-Q / Django-Q2** | Simpler to set up (single process, no separate broker), fine for small apps. But its retry/backoff story is thinner, it doesn't have Celery's ecosystem of monitoring (Flower) or the `acks_late`/`reject_on_worker_lost` crash-safety knobs this task explicitly requires. Rejected because the crash-safety requirement is a first-class constraint here, not a nice-to-have. |
| **Custom implementation (e.g. a Redis list as a queue, hand-rolled worker loop)** | Full control, no framework retry semantics to fight against. But we'd be re-implementing ack/redelivery, backoff, and dead-lettering from scratch — all of which Celery already provides and has hardened over a decade of production use. Rejected: this is exactly the kind of infrastructure code where "not invented here" adds risk without adding value for this use case. |

**Decision: Celery + Redis.** It gives us production-grade retry/crash semantics
for free, and Redis already needs to exist for the rate limiter, so there's no
extra infrastructure cost to introducing it as the broker too.

## Rate limiter: sliding window (Redis sorted set), not token bucket or fixed window

```
# Option A: Token bucket — Redis DECR + TTL
# Option B: Sliding window — Redis sorted set + ZREMRANGEBYSCORE   <- chosen
# Option C: Fixed window — Redis INCR + EXPIRE
```

**1. Why sliding window over the others:**
- *Fixed window (Option C)* is the simplest but has a well-known boundary bug:
  if 200 requests land in the last second of one window and another 200 land
  in the first second of the next, the provider sees 400 requests in ~1 second
  even though each window individually stayed "under 200." For a burst
  scenario (2,000 requests in 10s) this is exactly the failure mode we'd hit.
- *Token bucket (Option A)* is a good general-purpose limiter and handles
  bursts more gracefully than fixed window, but a naive `DECR` + `TTL`
  implementation has the same boundary problem as fixed window unless you
  add refill-rate logic, which starts to look like reimplementing sliding
  window with extra steps. Token bucket shines when you want to *allow*
  short bursts above the steady-state rate (e.g. API rate limits with burst
  allowances) — that's not what we want here: exceeding 200/min, even
  briefly, risks the provider suspending the account.
- *Sliding window (Option B)*, implemented as a Redis sorted set where the
  score is the request timestamp, gives an exact count of "requests in the
  last 60 seconds" at any instant, with no boundary artifact. This directly
  matches the requirement ("must respect the rate limit," not "should
  approximate it").

**2. How atomicity is guaranteed:**
The check ("how many requests in the window right now") and the increment
("record this request") must happen as one atomic unit, or two Celery workers
can both read "199 of 200" and both proceed, exceeding the limit. A client-side
`MULTI/EXEC` pipeline can batch commands atomically but can't make a *decision*
based on a value it just read within the same round trip. So we use a Lua
script executed via `EVAL` (`jobqueue/rate_limiter.py`): Redis runs the entire
script as a single, uninterruptible step, so "count, decide, record" happens
without any other client's command interleaving in the middle. This is proven
under contention in `SlidingWindowRateLimiterTests.test_concurrent_callers_never_exceed_limit`,
which fires 50 concurrent threads at a limiter capped at 20 and asserts exactly
20 (not 21, not 19) are admitted.

**3. Redis failure behaviour — fail open or closed:**
`SlidingWindowRateLimiter` takes a `fail_open` flag. For the email use case we
set `fail_open=False`: if Redis is unreachable, `.allow()` raises rather than
silently letting the send through. Rationale — exceeding the provider's cap can
get the whole account suspended, which blocks *every* tenant's transactional
email (order confirmations, OTP) until support fixes it. A delayed send (the
Celery task retries) is a much smaller cost than that outage. A different
rate-limited resource with lower stakes (e.g. a "for fun" analytics ping) might
reasonably choose `fail_open=True`.

## Handling worker crashes (SIGKILL)

- `task_acks_late = True`: the broker (Redis) only removes a task from the
  queue when it's acknowledged, and acknowledgement happens *after* the task
  function returns — not when the worker picks it up. If the worker process is
  killed mid-task, the ack never happens, so the task is still in the queue
  and Redis redelivers it to the next available worker.
- `task_reject_on_worker_lost = True`: makes this explicit — if Celery detects
  the worker process disappeared, it rejects (and thus requeues) the task
  rather than leaving it ambiguous.
- `worker_prefetch_multiplier = 1`: without this, a worker can prefetch a
  batch of tasks into its own memory before starting them. If it's killed
  mid-batch, every prefetched-but-unfinished task gets redelivered — including
  ones that may have partially executed. Setting this to 1 means a worker only
  holds the one task it's actually running, minimizing the blast radius of a
  crash to a single job.
- **Trade-off this implies:** `acks_late` guarantees "at-least-once" delivery,
  not "exactly-once." If a worker sends the email successfully and is killed
  *before* the ack round-trip completes, the task can be redelivered and the
  email sent twice. We accept this for transactional email (a duplicate order
  confirmation is a minor annoyance, not a correctness bug) rather than risk
  losing sends. If exactly-once mattered (e.g. charging a card), we'd add an
  idempotency key stored alongside the side effect, checked before acting.

## Rejected: `time.sleep()` for pacing

The rate limiter never blocks a worker with `time.sleep()` waiting for a slot.
Instead, a task that can't get a slot immediately re-raises via `self.retry()`
with a short fixed countdown and returns the worker to Celery's pool to work on
something else in the meantime. `time.sleep()` inside a task ties up an entire
worker process for the whole wait, which doesn't scale — with only a few
workers, a slow drain of a 2,000-job burst at 200/min (10 minutes) would leave
workers sleeping instead of processing other tenants' unrelated tasks.
