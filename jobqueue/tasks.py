"""
Celery task for sending transactional emails, respecting the provider's
200/minute limit and surviving worker crashes.

Key configuration (see config/settings.py):
  - task_acks_late=True: the broker only removes the task from the queue
    after the task *finishes* (ack), not when the worker picks it up.
    If the worker is SIGKILL'd mid-run, the task was never ack'd, so
    Redis (acting as broker) redelivers it to another worker. This is
    what prevents "lost" jobs on a crash.
  - worker_prefetch_multiplier=1: without this, a worker can prefetch a
    batch of tasks into memory; if it's killed, all of those in-flight
    but unacked tasks get redelivered at once, causing duplicate sends
    if some had actually completed before the kill (ack_late trades some
    duplicate-send risk for zero lost-send risk — see ANSWERS.md for the
    idempotency discussion this implies).
  - task_reject_on_worker_lost=True: if the worker process disappears
    (SIGKILL, OOM-killed), Celery explicitly requeues the task instead
    of leaving it in limbo.
"""
import random
from celery import shared_task
from celery.utils.log import get_task_logger
from django.core.mail import send_mail
from django.conf import settings

from .rate_limiter import email_rate_limiter, RateLimitExceeded
from .models import DeadLetterEmail

logger = get_task_logger(__name__)

MAX_RETRIES = 5


@shared_task(
    bind=True,
    max_retries=MAX_RETRIES,
    acks_late=True,
    reject_on_worker_lost=True,
)
def send_transactional_email(self, to_email: str, subject: str, body: str, simulate_failure: bool = False):
    """
    Sends one transactional email, respecting the global rate limit.

    Rate limiting strategy: rather than blocking the worker with
    time.sleep() until a slot frees up (which wastes a worker process for
    the whole wait and doesn't scale past a couple of workers), we check
    the limiter up front. If no slot is available, we re-raise as a retry
    with a short, fixed countdown (1s) — distinct from the exponential
    backoff used for genuine send failures below. This keeps the worker
    pool free to process other tenants'/other tasks' work in the meantime
    instead of blocking on a sleep.
    """
    limiter = email_rate_limiter()

    if not limiter.allow():
        raise self.retry(countdown=1, max_retries=None)  # not a "failure", just back-pressure

    try:
        if simulate_failure and self.request.retries == 0:
            # deterministic single failure for the "at least one retry" test
            raise RuntimeError("Simulated transient provider error (e.g. 503 from email API)")

        send_mail(
            subject=subject,
            message=body,
            from_email="noreply@artikate.example",
            recipient_list=[to_email],
            fail_silently=False,
        )
        logger.info("Sent email to %s", to_email)

    except Exception as exc:
        if self.request.retries >= self.max_retries:
            DeadLetterEmail.objects.create(
                to_email=to_email,
                subject=subject,
                body=body,
                last_error=str(exc),
                attempts=self.request.retries + 1,
            )
            logger.error("Dead-lettered email to %s after %s attempts", to_email, self.request.retries + 1)
            return

        # exponential backoff with jitter: 2^n seconds +/- randomness,
        # so a burst of failures doesn't all retry at exactly the same
        # moment and re-trigger the same rate-limit contention.
        backoff = (2 ** self.request.retries) + random.uniform(0, 1)
        raise self.retry(exc=exc, countdown=backoff)
