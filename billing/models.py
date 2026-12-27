import uuid

from django.conf import settings
from django.db import models


class BillingType(models.TextChoices):
    PIX = 'PIX', 'Pix'
    CREDIT_CARD = 'CREDIT_CARD', 'Credit Card'


class Cycle(models.TextChoices):
    MONTHLY = 'MONTHLY', 'Monthly'
    YEARLY = 'YEARLY', 'Yearly'


class Plan(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=255)
    monthly_price = models.DecimalField(max_digits=10, decimal_places=2)
    yearly_price = models.DecimalField(max_digits=10, decimal_places=2)
    features = models.JSONField(default=dict, blank=True)

    def __str__(self):
        return self.name

    def price_for(self, cycle):
        return {Cycle.MONTHLY: self.monthly_price, Cycle.YEARLY: self.yearly_price}[cycle]


class Customer(models.Model):
    """The Asaas customer of a user. The CPF/CNPJ is sent to Asaas and never stored here."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='billing_customer')
    asaas_customer_id = models.CharField(max_length=255, unique=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.user} - {self.asaas_customer_id}"


class Subscription(models.Model):
    class Status(models.TextChoices):
        PENDING = 'PENDING', 'Pending'
        ACTIVE = 'ACTIVE', 'Active'
        PAST_DUE = 'PAST_DUE', 'Past Due'
        CANCELED = 'CANCELED', 'Canceled'
        EXPIRED = 'EXPIRED', 'Expired'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='subscription')
    plan = models.ForeignKey(Plan, on_delete=models.RESTRICT)
    asaas_subscription_id = models.CharField(max_length=255, blank=True, null=True, db_index=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    billing_type = models.CharField(max_length=20, choices=BillingType.choices)
    cycle = models.CharField(max_length=20, choices=Cycle.choices)
    # "Paid through" date, derived from the payments (see services/state.py).
    next_due_date = models.DateField(blank=True, null=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.user} - {self.plan.name} ({self.status})"


class Payment(models.Model):
    class Status(models.TextChoices):
        PENDING = 'PENDING', 'Pending'
        # Card charge approved. The money only settles (RECEIVED) about 32 days later.
        CONFIRMED = 'CONFIRMED', 'Confirmed'
        RECEIVED = 'RECEIVED', 'Received'
        OVERDUE = 'OVERDUE', 'Overdue'
        REFUNDED = 'REFUNDED', 'Refunded'
        CHARGEBACK = 'CHARGEBACK', 'Chargeback'
        CANCELED = 'CANCELED', 'Canceled'

    PAID_STATUSES = (Status.CONFIRMED, Status.RECEIVED)
    OPEN_STATUSES = (Status.PENDING, Status.OVERDUE)

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='payments')
    # Null for one-off payments and for payments of a subscription that was replaced.
    subscription = models.ForeignKey(
        Subscription, on_delete=models.SET_NULL, related_name='payments', blank=True, null=True,
    )
    asaas_payment_id = models.CharField(max_length=255, unique=True, blank=True, null=True)
    value = models.DecimalField(max_digits=10, decimal_places=2)
    billing_type = models.CharField(max_length=20, choices=BillingType.choices)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    due_date = models.DateField()

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Payment {self.asaas_payment_id} - {self.status}"


class WebhookEvent(models.Model):
    """An Asaas event we handle. It stays unprocessed until its local row exists."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    event_id = models.CharField(max_length=255, unique=True)
    event = models.CharField(max_length=100)
    asaas_payment_id = models.CharField(max_length=255, blank=True, default='', db_index=True)
    asaas_subscription_id = models.CharField(max_length=255, blank=True, default='', db_index=True)
    # Only the fields we use: the raw payload can include a reusable card token.
    payload = models.JSONField(default=dict)
    asaas_created_at = models.DateTimeField()
    received_at = models.DateTimeField(auto_now_add=True)
    processed_at = models.DateTimeField(blank=True, null=True)

    def __str__(self):
        return f"{self.event} ({self.event_id})"
