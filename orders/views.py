from rest_framework.views import APIView
from rest_framework.response import Response
from .models import Order
from .serializers import BrokenOrderSummarySerializer, FixedOrderSummarySerializer


class BrokenOrderSummaryView(APIView):
    """
    Reproduces the regression described in Section 1.

    Root cause category: N+1 query, introduced indirectly.
    The view itself was never touched. What changed in the deploy was the
    serializer it depends on (see serializers.py) — a shared serializer
    module gained `customer` and `items` nested fields for an unrelated
    endpoint. This view imports that same serializer, so it inherited the
    N+1 without anyone touching orders/views.py.

    For a customer with N orders this issues:
      1 query to fetch orders
      + N queries for order.customer
      + N queries for order.items.all()
    = 1 + 2N queries. At N=200 that's 401 queries, each with network/DB
    round-trip overhead, which is what pushes an 80ms endpoint to 30s+.
    """

    def get(self, request):
        customer_id = request.query_params.get("customer_id")
        orders = Order.objects.filter(customer_id=customer_id)  # no select_related/prefetch_related
        serializer = BrokenOrderSummarySerializer(orders, many=True)
        return Response(serializer.data)


class FixedOrderSummaryView(APIView):
    """
    Fix: collapse the N+1 into a constant number of queries using
    select_related (for the FK -> customer, resolved via SQL JOIN) and
    prefetch_related (for the reverse FK -> items, resolved via a second
    query with an IN (...) clause, batched instead of per-row).

    Result: 2 queries total regardless of how many orders the customer has.
    """

    def get(self, request):
        customer_id = request.query_params.get("customer_id")
        orders = (
            Order.objects.filter(customer_id=customer_id)
            .select_related("customer")
            .prefetch_related("items")
        )
        serializer = FixedOrderSummarySerializer(orders, many=True)
        return Response(serializer.data)
