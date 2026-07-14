# ANSWERS.md

## Section 2 — What happens to in-flight tasks if the Celery worker process is SIGKILL'd?

With the default Celery configuration (`acks_late=False`), the worker acknowledges
a task to the broker as soon as it *starts* executing it, before the function
body runs. If the process is SIGKILL'd mid-run, the broker has already marked
that task as delivered and won't redeliver it — the task is silently lost, and
whatever partial work it did (or didn't do) is never retried.

This project sets `task_acks_late=True` in `config/settings.py`, which moves the
acknowledgement to *after* the task finishes successfully. If SIGKILL happens
mid-run, the ack never fires, Redis (our broker) still holds the task as
undelivered/unacknowledged, and it gets redelivered to another worker. Combined
with `task_reject_on_worker_lost=True` (Celery explicitly requeues if it detects
the worker vanished) and `worker_prefetch_multiplier=1` (a worker only holds one
task at a time, so a crash only affects the one job in flight, not a whole
prefetched batch), this gives us at-least-once delivery: a job is never silently
dropped because a worker died.

The trade-off is that "at least once" is not "exactly once" — if the email was
actually sent successfully but the worker died before the ack round-trip
completed, the same task can run again and send a duplicate email. For
transactional email this is an acceptable trade-off (a duplicate confirmation
is a minor annoyance); for a payment-charging task we'd add an idempotency key
persisted alongside the side effect and checked before acting, so a redelivered
task can detect "I already did this" and no-op.

---

## Section 3 — Failure modes of thread-local tenant scoping in async Django

**The failure mode:** `threading.local()` stores one value per OS thread. That
assumption holds in classic synchronous Django, where one request = one thread
for its entire lifetime. It breaks in async Django (ASGI, `async def` views)
because the event loop can run many concurrent requests' coroutines on the
*same* thread, interleaved with each other at every `await` point. Concrete
failure sequence:

1. Request for Tenant A comes in, middleware sets `thread_local.tenant_id = A`.
2. The view does `await some_io_call()`. The event loop, still on the same
   thread, switches to a different coroutine — Request for Tenant B — while A's
   request is suspended waiting on I/O.
3. Tenant B's middleware sets `thread_local.tenant_id = B` (same thread, same
   thread-local storage).
4. The event loop resumes Tenant A's coroutine. It reads `thread_local.tenant_id`
   and gets `B` — Tenant A's queries are now silently scoped to Tenant B's data,
   or vice versa depending on timing. This is exactly the class of bug the
   isolation requirement exists to prevent, and it's caused by the isolation
   mechanism itself.

**What I'd change, and why:** use `contextvars.ContextVar` instead of
`threading.local()` (this is what `tenants/context.py` in this submission
actually does). `contextvars` was added to Python specifically to solve this
problem: asyncio copies the current context for each `Task` it creates, so a
value set in one coroutine is isolated to that coroutine's context and any
children it awaits — it does not leak into a sibling coroutine scheduled on the
same OS thread. Django's async request handling creates a new context per
request for this reason, so `ContextVar.set()` in middleware and `.get()` later
in the same request's call chain stays correctly scoped even when multiple
requests interleave on one thread. `contextvars` works identically in sync
Django too, so there's no cost to using it unconditionally rather than
branching sync/async code paths.

One remaining gap even with `contextvars`: if a view manually spawns a *new*
thread (e.g. `threading.Thread(target=...)`) rather than an asyncio task, that
new thread does **not** inherit the context automatically — you'd need to pass
the tenant id into the thread explicitly and re-set it there. Contextvars solve
the coroutine-interleaving problem; they don't solve "I started an unrelated OS
thread and forgot to carry the value into it."

---

## Section 4 — Question B: Pagination Trade-offs (offset vs. cursor)

**Offset-based pagination** (`LIMIT 20 OFFSET 4000`, via DRF's `PageNumberPagination`)
is simple to implement and lets users jump to an arbitrary page number, which
matches a classic "page 1, 2, 3…" UI. Its real-world cost shows up at scale in
two ways. First, database scan behaviour: `OFFSET 4000` doesn't skip
efficiently — the database still has to scan and discard the first 4,000 rows
before returning row 4,001, so query time grows with the offset, not just the
page size; on a 10,000-row table this is survivable, but the same pattern on a
10M-row table becomes a real cost. Second, data mutation during pagination: if
rows are inserted or deleted between two page requests, offset pagination can
show the same row twice or skip a row entirely, because "row 4,001" is a
different row once the underlying order shifts — a real problem for infinite
scroll where the list is being actively written to while the user scrolls.

**Cursor-based pagination** (encode the last-seen row's sort key, typically
`id` or `created_at`, and query `WHERE id > last_seen_id ORDER BY id LIMIT 20`)
avoids both problems: the query uses an indexed inequality instead of a growing
offset, so it stays fast regardless of how deep into the list you are, and
because the cursor is a value tied to a specific row rather than a positional
offset, insertions/deletions elsewhere in the list don't cause skips or
duplicates for the pages already fetched. The cost is that you lose "jump to
page 7" — cursors are inherently sequential, next/previous only, which is fine
for infinite scroll but awkward for a numbered-pages UI.

**When I'd choose which:** offset pagination for small-to-medium, relatively
static datasets with a UI that needs page numbers (e.g. an admin table with a
few thousand rows). Cursor pagination for anything with mobile infinite scroll,
high write-throughput underneath the list, or a dataset large enough that
`OFFSET` scan cost becomes measurable — which, for the 10,000-record endpoint
in this question, I'd lean towards once growth beyond 10,000 is expected,
since the migration cost of switching pagination strategies later (client and
server) is higher than picking cursor pagination up front.

---

## Section 4 — Question C: File Upload Security

Five distinct attack vectors and Django-application-layer mitigations (no CDN/WAF):

1. **Content-type / extension spoofing (malicious executable disguised as an
   image).** An uploaded `shell.php.jpg` or a PHP payload with a `.png`
   extension can end up served or executed if the server trusts the client-sent
   `Content-Type` or the filename extension. Mitigation: don't trust
   `request.FILES['file'].content_type`; validate actual file content, e.g. via
   Pillow's `Image.open(file).verify()` for images, and reject anything that
   doesn't parse as the format it claims to be. Generate the stored filename
   server-side (e.g. a UUID) rather than persisting the client's filename or
   extension.

2. **Path traversal via filename.** A filename like `../../settings.py` or
   `..\\..\\wsgi.py`, if concatenated into a save path, can write outside the
   intended upload directory. Mitigation: never build paths from the raw
   client filename; use Django's `FileSystemStorage.get_valid_name()` /
   `get_available_name()`, or better, generate the filename entirely
   server-side and store the original name only as metadata in the DB, never
   as part of the filesystem path.

3. **Unrestricted file size (denial of service via disk/memory exhaustion).**
   A very large upload can exhaust disk space or memory (Django buffers small
   uploads in memory via `MemoryFileUploadHandler` by default). Mitigation: set
   `DATA_UPLOAD_MAX_MEMORY_SIZE` and `FILE_UPLOAD_MAX_MEMORY_SIZE` to sane
   limits, and validate `request.FILES['file'].size` against a per-endpoint
   maximum before doing any processing, rejecting oversized uploads with a 413
   before they're written to disk.

4. **Stored XSS via SVG or HTML-capable file types.** An uploaded `.svg` can
   contain `<script>` tags, and if it's later served with a browser-rendered
   content type (rather than forced download), it executes in the context of
   your domain when viewed. Mitigation: serve all user uploads from a
   separate domain/subdomain with no cookies/session scope (or via
   `Content-Disposition: attachment` to force download rather than inline
   render), and set `Content-Type` explicitly server-side based on verified
   file content rather than trusting what's uploaded — don't allow SVG uploads
   at all if you don't have an XML sanitizer in the pipeline (e.g. stripping
   `<script>`, `on*` event attributes, and external references before storage).

5. **Zip bombs / decompression attacks on archive uploads.** If the app accepts
   `.zip`/`.tar` uploads and extracts them (e.g. a "bulk import" feature), a
   small crafted archive can decompress to gigabytes and exhaust disk or
   memory. Mitigation: never extract untrusted archives directly; if
   extraction is required, enforce a maximum decompressed size and file count
   by reading the archive's central directory metadata first (e.g.
   `zipfile.ZipFile.infolist()` sizes) before extracting, and cap both, aborting
   the extraction loop the moment either limit is exceeded.

*(Two of the three Section 4 questions answered per the assessment's
instructions — Question A, Django Admin performance, was left unanswered as
permitted.)*
