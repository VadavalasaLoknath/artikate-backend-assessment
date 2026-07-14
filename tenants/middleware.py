from django.http import JsonResponse
from .context import set_current_tenant_id, reset_current_tenant
from .models import Tenant


class TenantMiddleware:
    """
    Resolves the tenant for the full request lifecycle and guarantees
    cleanup afterwards (in a `finally`), so a request for tenant A can
    never leak its context into whatever handles the next request on the
    same thread/task.

    Resolution order:
      1. X-Tenant-ID header carrying a decoded JWT claim (in a real system
         this would be verified via the JWT signature; here we accept a
         pre-decoded header to keep the example focused on scoping, not
         auth).
      2. Subdomain, e.g. acme.artikate.example -> tenant "acme".
    """

    def __init__(self, get_response):
        self.get_response = get_response

    # Paths that don't belong to a tenant-scoped API and shouldn't require
    # tenant resolution (admin, profiler, section 1/2 endpoints which are
    # separate exercises in this assessment repo).
    EXEMPT_PREFIXES = ("/admin", "/silk", "/api/orders")

    def __call__(self, request):
        if request.path.startswith(self.EXEMPT_PREFIXES):
            return self.get_response(request)

        tenant = self._resolve_tenant(request)
        if tenant is None:
            return JsonResponse({"error": "Unknown or missing tenant"}, status=400)

        token = set_current_tenant_id(tenant.id)
        try:
            response = self.get_response(request)
        finally:
            # Always clean up, even if the view raised — otherwise a
            # thread-pool-reused worker could serve tenant A's context
            # to tenant B's request.
            reset_current_tenant(token)
        return response

    def _resolve_tenant(self, request):
        jwt_tenant_claim = request.headers.get("X-Tenant-ID")
        if jwt_tenant_claim:
            return Tenant.objects.filter(subdomain=jwt_tenant_claim).first()

        host = request.get_host().split(":")[0]
        subdomain = host.split(".")[0]
        return Tenant.objects.filter(subdomain=subdomain).first()
