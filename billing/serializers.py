import re
from decimal import Decimal

from rest_framework import serializers

from .models import BillingType, Cycle, Plan, Subscription

# CPF: 11 digits. CNPJ: 14 characters; the first 12 may be letters (alphanumeric CNPJ, 2026).
CPF_CNPJ_PATTERN = re.compile(r'[0-9]{11}|[0-9A-Z]{12}[0-9]{2}')


class PlanSerializer(serializers.ModelSerializer):
    class Meta:
        model = Plan
        fields = ['id', 'name', 'monthly_price', 'yearly_price', 'features']


class SubscriptionSerializer(serializers.ModelSerializer):
    plan = PlanSerializer(read_only=True)

    class Meta:
        model = Subscription
        fields = ['id', 'status', 'billing_type', 'cycle', 'next_due_date', 'plan']


class CpfCnpjField(serializers.CharField):
    """Accepts a CPF or CNPJ with or without punctuation. Asaas checks the digits."""

    def to_internal_value(self, data):
        value = re.sub(r'[.\-/\s]', '', super().to_internal_value(data)).upper()
        if not CPF_CNPJ_PATTERN.fullmatch(value):
            raise serializers.ValidationError('Enter a valid CPF or CNPJ.')
        return value


class SubscribeInputSerializer(serializers.Serializer):
    plan_id = serializers.UUIDField()
    billing_type = serializers.ChoiceField(choices=BillingType.choices)
    cycle = serializers.ChoiceField(choices=Cycle.choices)
    cpf_cnpj = CpfCnpjField()


class PaymentInputSerializer(serializers.Serializer):
    # Not required here because a project that overrides PaymentView.get_amount may not need it.
    value = serializers.DecimalField(
        max_digits=10, decimal_places=2, min_value=Decimal('0.01'), required=False,
    )
    billing_type = serializers.ChoiceField(choices=BillingType.choices)
    description = serializers.CharField(max_length=500, required=False, default='One-off payment')
    cpf_cnpj = CpfCnpjField()
