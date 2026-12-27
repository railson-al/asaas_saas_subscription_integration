from django.contrib import admin

from .models import Customer, Payment, Plan, Subscription, WebhookEvent


@admin.register(Plan)
class PlanAdmin(admin.ModelAdmin):
    list_display = ('name', 'monthly_price', 'yearly_price')


@admin.register(Customer)
class CustomerAdmin(admin.ModelAdmin):
    list_display = ('user', 'asaas_customer_id', 'created_at')


@admin.register(Subscription)
class SubscriptionAdmin(admin.ModelAdmin):
    list_display = ('user', 'plan', 'status', 'billing_type', 'cycle', 'next_due_date')
    list_filter = ('status', 'billing_type', 'cycle')


@admin.register(Payment)
class PaymentAdmin(admin.ModelAdmin):
    list_display = ('user', 'asaas_payment_id', 'subscription', 'value', 'status', 'due_date')
    list_filter = ('status', 'billing_type')


@admin.register(WebhookEvent)
class WebhookEventAdmin(admin.ModelAdmin):
    list_display = ('event', 'asaas_payment_id', 'asaas_subscription_id', 'received_at', 'processed_at')
    list_filter = ('event', ('processed_at', admin.EmptyFieldListFilter))
