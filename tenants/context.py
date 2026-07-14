"""
Tenant context storage.

We use contextvars.ContextVar rather than plain thread-locals. See
ANSWERS.md for the full explanation; short version: a single OS thread
can interleave multiple concurrent requests' coroutines in async Django
(ASGI + async views), so a thread-local would leak tenant A's context
into tenant B's request if they happen to run on the same thread.
contextvars are copied per-Task/coroutine context by asyncio, so each
concurrent request gets its own isolated value even on a shared thread.
"""
import contextvars

_current_tenant_id = contextvars.ContextVar("current_tenant_id", default=None)


def set_current_tenant_id(tenant_id):
    return _current_tenant_id.set(tenant_id)


def get_current_tenant_id():
    return _current_tenant_id.get()


def reset_current_tenant(token):
    _current_tenant_id.reset(token)
