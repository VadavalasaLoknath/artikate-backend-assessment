# Artikate Studio — Backend Developer Assessment

Solutions for all four required sections. Written reasoning lives in
`INCIDENT_LOG.md` (Section 1), `DESIGN.md` (Section 2 architecture),
`ANSWERS.md` (Section 2 SIGKILL question, Section 3 async question, and
two of Section 4's written questions), plus docstrings/comments inline in
the code referenced from each doc.

## Project layout

```
config/       Django project settings, urls, Celery app config
orders/       Section 1 — N+1 query diagnosis and fix
jobqueue/     Section 2 — rate-limited Celery job queue + Redis rate limiter
tenants/      Section 3 — automatic multi-tenant ORM scoping
INCIDENT_LOG.md   Section 1 investigation narrative
DESIGN.md         Section 2 architecture decisions and trade-offs
ANSWERS.md        Section 2 SIGKILL answer, Section 3 async answer, Section 4 (B & C)
```

## Setup (should take under 5 minutes)

Requires Python 3.11+ and a Redis instance (used both as the Celery broker and
as the rate limiter's backing store).

```bash
# 1. Start Redis
docker compose up -d
# (or: install/run redis-server locally if you'd rather not use Docker)

# 2. Install dependencies
python -m venv venv && source venv/bin/activate
pip install -r requirements.txt

# 3. Apply migrations
python manage.py migrate

# 4. Run the test suite (15 tests, all three sections)
python manage.py test
```

Expected output: `Ran 15 tests ... OK`.

## Running things manually

**Section 1 — see the N+1 live:**
```bash
python manage.py runserver
# in another shell, create a customer with 200+ orders via the Django shell,
# then compare:
curl "http://localhost:8000/api/orders/summary/broken/?customer_id=1"
curl "http://localhost:8000/api/orders/summary/?customer_id=1"
# compare query counts at http://localhost:8000/silk/requests/
```

**Section 2 — run a Celery worker and submit jobs:**
```bash
celery -A config worker --loglevel=info
# in another shell:
python manage.py shell -c "
from jobqueue.tasks import send_transactional_email
for i in range(500):
    send_transactional_email.delay(f'user{i}@example.com', 'Order confirmed', 'body', i == 250)
"
```
Emails are sent via Django's console email backend by default in this
assessment repo (nothing external is actually contacted) — see the worker log
for each "send". Dead-lettered jobs (permanently failed after retries) land in
the `DeadLetterEmail` model, viewable via `python manage.py shell` or the admin.

**Section 3 — multi-tenant isolation:**
Exercised entirely through the test suite (`tenants/tests.py`); the middleware
resolves tenant either from an `X-Tenant-ID` header or from the request's
subdomain — see `tenants/middleware.py`.

## Design notes on scope

- Django's console email backend is used instead of a real provider — swapping
  in a real SMTP/API-based backend is a one-line settings change
  (`EMAIL_BACKEND`) and doesn't affect anything this assessment evaluates.
- SQLite is used for simplicity/zero-setup; nothing in Sections 1–3 depends on
  Postgres-specific behaviour.
- Section 5 (optional Loom recording) is not included in this submission.
