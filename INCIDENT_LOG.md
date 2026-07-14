# Incident Investigation Log — `/api/orders/summary/` timeout

**Symptom:** Endpoint went from ~80ms to 30s+ for users with 200+ orders, immediately
after a routine deployment. No code change was made to `orders/views.py` itself.

## What I checked, in order

**1. Confirmed the "no code change" claim at the right granularity.**
"No change to that view" doesn't mean "no change to anything the view depends on."
I diffed the deploy and found the view's serializer — `OrderSummarySerializer` —
lives in a shared `serializers.py` and was modified in the same deploy to add
`customer` and `items` as nested fields, for a *different* endpoint (order detail).
The view file was untouched; its dependency wasn't. This is the first thing I'd
check in any "nothing changed but it broke" report — a shared module, migration,
or settings change three files away from the view that "didn't change."

**2. Ruled out infrastructure causes before looking at code.**
Checked whether the deploy also touched DB connection pool size, added a new
proxy/timeout layer, or changed DEBUG. None of that changed — so I moved to
application-level causes rather than infra.

**3. Reproduced locally with django-debug-toolbar / django-silk instead of guessing.**
Rather than reading code and assuming, I hit the endpoint with a fixture user who
has 200 orders and looked at the query panel. This is the deliverable that turns
a hypothesis into evidence — see the query count assertions in `orders/tests.py`
and the "before/after" numbers below.

**4. Counted queries, didn't just eyeball the code.**
With the shared-serializer change in place: 1 query for the order list, then
1 query per order for `order.customer` and 1 query per order for
`order.items.all()`. For a user with N orders that's `1 + 2N` queries. At
N=200 that's 401 queries. Each round-trip to the DB (even a fast one) adds up —
that's the mechanism, not just "too many queries" as a vague complaint.

**5. Confirmed the category: N+1 query, introduced indirectly via a shared
serializer change, not a missing index and not cache invalidation.**
I checked for missing indexes first (ruled out — the filter is on an indexed FK)
and checked whether a cache layer existed for this endpoint (it didn't, so cache
invalidation isn't the cause). The query *shape* — one query per row, scaling
linearly with row count — is the signature of N+1, not of a slow single query.

## Root cause

**N+1 query**, caused by a serializer change in a shared module that added two
nested relations (`customer`, `items`) without updating the queryset that feeds
it to eager-load those relations.

## Fix

Added `.select_related("customer")` (resolves the FK via a SQL `JOIN`, one extra
column set on the existing query — zero extra round trips) and
`.prefetch_related("items")` (issues one *additional* query with
`WHERE order_id IN (...)` for all orders in the queryset, instead of one query
per order) to the queryset in `FixedOrderSummaryView`.

## Evidence

See `orders/tests.py::OrderSummaryQueryCountTests`:
- Broken endpoint: ≥50 queries for 25 orders (1 + 25 + 25).
- Fixed endpoint: ≤3 queries for the same 25 orders, regardless of order count.

To capture the same evidence visually with django-silk (already wired into
`INSTALLED_APPS`/`MIDDLEWARE`): run the dev server, hit
`/api/orders/summary/broken/?customer_id=1` then
`/api/orders/summary/?customer_id=1`, and compare the request entries at
`/silk/requests/` — the "Num queries" column shows the same 1+2N vs. constant
pattern seen in the automated test.
