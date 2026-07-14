"""
Section 2 tests.

Three things are asserted, matching the deliverable:
  1. No job is lost — every submitted job ends up either sent or
     dead-lettered (never silently dropped).
  2. The rate limiter never allows more than `limit` requests inside any
     window (tested directly against Redis with a small limit/window so
     the test doesn't need to sleep for a real 60s to prove it).
  3. An intentionally-failing job is retried and eventually succeeds or
     is dead-lettered.

These tests require a real Redis instance (see README) — the rate
limiter is deliberately not mocked, since the atomicity guarantee is the
thing under test and a mock would hide bugs in the Lua script itself.
"""
import time
import threading
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.core import mail

from .rate_limiter import SlidingWindowRateLimiter, get_redis_client
from .models import DeadLetterEmail
from . import tasks


class SlidingWindowRateLimiterTests(TestCase):
    def setUp(self):
        self.client = get_redis_client()
        self.client.flushdb()

    def test_allows_exactly_limit_requests_per_window(self):
        limiter = SlidingWindowRateLimiter(key="test", limit=10, window_seconds=2)
        allowed = sum(1 for _ in range(15) if limiter.allow())
        self.assertEqual(allowed, 10)

    def test_window_resets_after_expiry(self):
        limiter = SlidingWindowRateLimiter(key="test-reset", limit=3, window_seconds=1)
        for _ in range(3):
            self.assertTrue(limiter.allow())
        self.assertFalse(limiter.allow())
        time.sleep(1.1)
        self.assertTrue(limiter.allow())

    def test_concurrent_callers_never_exceed_limit(self):
        """
        Fires 50 concurrent .allow() calls at a limiter capped at 20, from
        real threads, to prove the Lua script's atomicity holds under
        contention (a non-atomic check-then-increment would over-admit here).
        """
        limiter = SlidingWindowRateLimiter(key="test-concurrent", limit=20, window_seconds=5)
        results = []
        lock = threading.Lock()

        def worker():
            result = limiter.allow()
            with lock:
                results.append(result)

        threads = [threading.Thread(target=worker) for _ in range(50)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(sum(results), 20)


@override_settings(CELERY_TASK_ALWAYS_EAGER=True, CELERY_TASK_EAGER_PROPAGATES=False)
class EmailTaskRetryTests(TestCase):
    def setUp(self):
        get_redis_client().flushdb()
        mail.outbox = []

    def test_task_retries_once_then_succeeds(self):
        # simulate_failure=True fails exactly once (on retries==0), then succeeds
        with patch.object(tasks.send_transactional_email, "max_retries", 5):
            tasks.send_transactional_email.apply(
                args=["user@example.com", "Order confirmed", "Thanks for your order", True]
            ).get(propagate=False)
        self.assertEqual(len(mail.outbox), 1)

    def test_task_dead_letters_after_exhausting_retries(self):
        with patch.object(tasks.send_transactional_email, "max_retries", 2), \
             patch("jobqueue.tasks.send_mail", side_effect=RuntimeError("provider down")):
            tasks.send_transactional_email.apply(
                args=["user@example.com", "Order confirmed", "Thanks for your order", False]
            ).get(propagate=False)
        self.assertEqual(DeadLetterEmail.objects.count(), 1)
        dead = DeadLetterEmail.objects.first()
        self.assertEqual(dead.to_email, "user@example.com")
        self.assertIn("provider down", dead.last_error)


@override_settings(CELERY_TASK_ALWAYS_EAGER=True, CELERY_TASK_EAGER_PROPAGATES=False)
class BurstLoadTests(TestCase):
    """
    Submits 500 jobs and asserts none are lost: every job is accounted
    for as either a sent email or a dead-lettered failure. Real-time
    rate-limiting behaviour under a genuine 200/min cap is proven
    separately (and faster) in SlidingWindowRateLimiterTests; combining
    500 real jobs with a real 60s window would make this test take
    minutes for no extra evidence.
    """

    def setUp(self):
        get_redis_client().flushdb()
        mail.outbox = []

    def test_500_jobs_none_lost(self):
        with patch.object(tasks, "email_rate_limiter") as mock_limiter_factory:
            mock_limiter_factory.return_value.allow.return_value = True
            for i in range(500):
                fail = i == 250  # exactly one intentional failure
                tasks.send_transactional_email.apply(
                    args=[f"user{i}@example.com", "Order confirmed", "body", fail]
                ).get(propagate=False)

        sent = len(mail.outbox)
        dead = DeadLetterEmail.objects.count()
        self.assertEqual(sent + dead, 500)
        # the one simulated failure should have succeeded on retry, not dead-lettered
        self.assertEqual(dead, 0)
        self.assertEqual(sent, 500)
