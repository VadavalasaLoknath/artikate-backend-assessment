from django.db import models
from .context import get_current_tenant_id


class TenantManager(models.Manager):
    """
    Automatically scopes every queryset to the current tenant.

    Overriding get_queryset() means this applies to .all(), .filter(),
    .get(), .count() — everything, since they all build on get_queryset().
    A developer calling Order.objects.filter(status="paid") gets tenant
    scoping "for free" without knowing tenant context exists.

    Deliberate failure mode: if no tenant is set (e.g. a background script
    run outside request/task context), we raise rather than silently
    returning .none() or, worse, all tenants' rows. Silently returning
    everything would be the actual data leak this exercise is trying to
    prevent; failing loudly is the safer default.
    """

    def get_queryset(self):
        tenant_id = get_current_tenant_id()
        if tenant_id is None:
            raise RuntimeError(
                "No tenant context is set. Refusing to run an unscoped query "
                "against a tenant-scoped model. If this is a legitimate "
                "cross-tenant admin operation, use Order.all_tenants.all() "
                "explicitly instead of Order.objects."
            )
        return super().get_queryset().filter(tenant_id=tenant_id)


class UnscopedManager(models.Manager):
    """Escape hatch for legitimate cross-tenant operations (e.g. admin
    tooling, data migrations). Must be called explicitly by name, so it
    can never be hit by accident the way objects.all() could be."""
    pass
