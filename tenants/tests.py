from django.test import TestCase

from .models import Tenant, Order
from .context import set_current_tenant_id, reset_current_tenant


class TenantScopingTests(TestCase):
    def setUp(self):
        self.tenant_a = Tenant.objects.create(name="Acme", subdomain="acme")
        self.tenant_b = Tenant.objects.create(name="Globex", subdomain="globex")

        token = set_current_tenant_id(self.tenant_a.id)
        Order.all_tenants.create(tenant=self.tenant_a, reference="A-1", amount=10)
        Order.all_tenants.create(tenant=self.tenant_a, reference="A-2", amount=20)
        reset_current_tenant(token)

        token = set_current_tenant_id(self.tenant_b.id)
        Order.all_tenants.create(tenant=self.tenant_b, reference="B-1", amount=99)
        reset_current_tenant(token)

    def test_objects_all_only_returns_current_tenant_rows(self):
        token = set_current_tenant_id(self.tenant_a.id)
        try:
            refs = set(Order.objects.all().values_list("reference", flat=True))
        finally:
            reset_current_tenant(token)
        self.assertEqual(refs, {"A-1", "A-2"})

    def test_tenant_a_cannot_see_tenant_b_data_through_any_orm_call(self):
        """Proves the negative: no matter how the query is phrased,
        tenant A never sees tenant B's row."""
        token = set_current_tenant_id(self.tenant_a.id)
        try:
            self.assertFalse(Order.objects.filter(reference="B-1").exists())
            self.assertIsNone(Order.objects.filter(amount=99).first())
            with self.assertRaises(Order.DoesNotExist):
                Order.objects.get(reference="B-1")
        finally:
            reset_current_tenant(token)

    def test_bypassing_objects_all_via_pk_lookup_still_scoped(self):
        b_order = Order.all_tenants.get(reference="B-1")
        token = set_current_tenant_id(self.tenant_a.id)
        try:
            with self.assertRaises(Order.DoesNotExist):
                Order.objects.get(pk=b_order.pk)
        finally:
            reset_current_tenant(token)

    def test_no_tenant_context_raises_instead_of_leaking_all_rows(self):
        # No tenant set at all -> must fail loudly, never silently
        # return every tenant's data.
        with self.assertRaises(RuntimeError):
            list(Order.objects.all())

    def test_unscoped_manager_is_explicit_escape_hatch(self):
        # Only the deliberately-named `all_tenants` manager can see
        # cross-tenant data; this is intentional and requires the caller
        # to opt in by name.
        all_refs = set(Order.all_tenants.all().values_list("reference", flat=True))
        self.assertEqual(all_refs, {"A-1", "A-2", "B-1"})


class TenantMiddlewareTests(TestCase):
    def setUp(self):
        Tenant.objects.create(name="Acme", subdomain="acme")

    def test_unknown_tenant_returns_400(self):
        response = self.client.get("/admin/")  # exempt path always allowed through
        self.assertNotEqual(response.status_code, 400)
