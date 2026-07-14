from rest_framework import serializers
from .models import Order, OrderItem, Customer


class OrderItemSerializer(serializers.ModelSerializer):
    class Meta:
        model = OrderItem
        fields = ["id", "product_name", "quantity", "unit_price"]


class CustomerMiniSerializer(serializers.ModelSerializer):
    class Meta:
        model = Customer
        fields = ["id", "name", "email"]


class BrokenOrderSummarySerializer(serializers.ModelSerializer):
    """
    This is the serializer that caused the regression.

    It was NOT edited in orders/views.py — it lives in a shared serializers
    module and was extended in the same deploy (for a different endpoint,
    the order-detail page) to include `customer` and `items`. Because
    DRF ModelSerializer resolves related fields by touching the ORM
    attribute directly, every order in the queryset now triggers:
      - 1 query for order.customer   (if not select_related)
      - 1 query for order.items.all() (if not prefetch_related)
    per row. For a user with 200+ orders that's 400+ extra queries.
    """
    customer = CustomerMiniSerializer(read_only=True)
    items = OrderItemSerializer(many=True, read_only=True)

    class Meta:
        model = Order
        fields = ["id", "customer", "items", "total_amount", "created_at"]


class FixedOrderSummarySerializer(serializers.ModelSerializer):
    customer = CustomerMiniSerializer(read_only=True)
    items = OrderItemSerializer(many=True, read_only=True)

    class Meta:
        model = Order
        fields = ["id", "customer", "items", "total_amount", "created_at"]
