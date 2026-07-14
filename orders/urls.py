from django.urls import path
from .views import BrokenOrderSummaryView, FixedOrderSummaryView

urlpatterns = [
    path("summary/broken/", BrokenOrderSummaryView.as_view(), name="order-summary-broken"),
    path("summary/", FixedOrderSummaryView.as_view(), name="order-summary"),
]
