"""
Section 1 tests.

These assert the *measurable* claim from the incident log: the broken
endpoint issues O(N) queries for N orders, the fixed endpoint issues a
constant number of queries. We use Django's assertNumQueries rather than
django-silk here so the test suite doesn't require the profiler running,
but the same evidence is what django-silk's request log shows (see
DESIGN.md / README for the profiler screenshot instructions).
"""
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.db import connection
from django.urls import reverse
from rest_framework.test import APIClient
from django.conf import settings

from .models import Customer, Order, OrderItem

# django-silk's own middleware issues its own bookkeeping queries (it logs
# every query it observes back into its own tables), which would inflate
# the counts we're trying to measure here. We test the *application*
# query count in isolation and rely on manual/README instructions for
# capturing the actual django-silk profiler evidence against a running
# server, where its overhead is expected and fine.
_MIDDLEWARE_WITHOUT_SILK = [m for m in settings.MIDDLEWARE if "silk" not in m]


@override_settings(MIDDLEWARE=_MIDDLEWARE_WITHOUT_SILK)
class OrderSummaryQueryCountTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.customer = Customer.objects.create(name="Priya Shah", email="priya@example.com")
        for i in range(25):
            order = Order.objects.create(customer=self.customer, total_amount=100 + i)
            OrderItem.objects.create(order=order, product_name=f"Item {i}", quantity=1, unit_price=100)

    def test_broken_endpoint_scales_queries_with_order_count(self):
        url = reverse("order-summary-broken") + f"?customer_id={self.customer.id}"
        with CaptureQueriesContext(connection) as ctx:
            response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        # 1 (orders) + 25 (customer per row) + 25 (items per row) = 51
        self.assertGreaterEqual(len(ctx.captured_queries), 50)

    def test_fixed_endpoint_uses_constant_queries(self):
        url = reverse("order-summary") + f"?customer_id={self.customer.id}"
        with CaptureQueriesContext(connection) as ctx:
            response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        # select_related JOIN (1 query) + prefetch_related items (1 query) = 2
        self.assertLessEqual(len(ctx.captured_queries), 3)

    def test_fixed_endpoint_returns_same_data_shape_as_broken(self):
        broken_url = reverse("order-summary-broken") + f"?customer_id={self.customer.id}"
        fixed_url = reverse("order-summary") + f"?customer_id={self.customer.id}"
        broken = self.client.get(broken_url).json()
        fixed = self.client.get(fixed_url).json()
        self.assertEqual(len(broken), len(fixed))
        self.assertEqual(broken[0]["customer"]["email"], fixed[0]["customer"]["email"])
