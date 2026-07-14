from django.db import models
from .managers import TenantManager, UnscopedManager


class Tenant(models.Model):
    name = models.CharField(max_length=200)
    subdomain = models.CharField(max_length=100, unique=True)


class Order(models.Model):
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE)
    reference = models.CharField(max_length=50)
    amount = models.DecimalField(max_digits=10, decimal_places=2)

    objects = TenantManager()
    all_tenants = UnscopedManager()  # explicit, intentional bypass only
