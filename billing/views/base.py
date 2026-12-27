from rest_framework import status
from rest_framework.exceptions import APIException, NotFound, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from ..models import BillingType
from ..services import asaas_service


class Conflict(APIException):
    status_code = status.HTTP_409_CONFLICT
    default_code = 'conflict'


class SubscriptionChanged(Conflict):
    default_detail = 'Your subscription changed while this request was running. Check it and try again.'


class BillingAPIView(APIView):
    """Authenticated view whose errors are {"error": "...", "fields": {...}}."""
    permission_classes = [IsAuthenticated]

    def validate(self, serializer_class):
        serializer = serializer_class(data=self.request.data)
        serializer.is_valid(raise_exception=True)
        return serializer.validated_data

    def handle_exception(self, exc):
        if isinstance(exc, ValidationError):
            return Response({'error': 'Invalid input.', 'fields': exc.detail}, status=exc.status_code)
        if isinstance(exc, (asaas_service.AsaasAPIException, NotFound, Conflict)):
            return Response({'error': str(exc.detail)}, status=exc.status_code)
        return super().handle_exception(exc)


def charge_details(charge, billing_type):
    """
    What the customer needs to pay a charge. The charge already exists at this
    point, so a QR code failure is not an error: GET pix/pending/ returns it later.
    """
    details = {}
    if charge.get('invoiceUrl'):
        details['invoice_url'] = charge['invoiceUrl']
    if billing_type == BillingType.PIX:
        try:
            details['pix'] = asaas_service.get_pix_qrcode(charge['id'])
        except asaas_service.AsaasAPIException:
            pass  # already logged by the service
    return details
