"""Validation of payment objects sent by Asaas, in webhooks and in API responses."""
from rest_framework import serializers


class InvalidPayload(ValueError):
    """Asaas sent something we cannot use."""


class AsaasPaymentSerializer(serializers.Serializer):
    id = serializers.CharField(max_length=255)
    subscription = serializers.CharField(max_length=255, required=False, allow_null=True, default=None)
    value = serializers.DecimalField(max_digits=10, decimal_places=2)
    dueDate = serializers.DateField(input_formats=['iso-8601'])
    billingType = serializers.CharField(max_length=20)


def parse_payment(data):
    serializer = AsaasPaymentSerializer(data=data)
    if not serializer.is_valid():
        raise InvalidPayload(f'invalid payment: {serializer.errors}')
    return serializer.validated_data
