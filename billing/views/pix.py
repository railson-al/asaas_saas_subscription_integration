from rest_framework.exceptions import NotFound
from rest_framework.response import Response

from ..models import BillingType, Payment
from ..services import asaas_service
from .base import BillingAPIView


class PendingPixView(BillingAPIView):
    def get(self, request):
        # Oldest first: Asaas creates the next charge weeks ahead, and an overdue one can still be paid.
        payment = (
            Payment.objects
            .filter(user=request.user, billing_type=BillingType.PIX, status__in=Payment.OPEN_STATUSES)
            .order_by('due_date', 'created_at')
            .first()
        )
        if not payment:
            raise NotFound('No pending PIX payment')

        pix_data = asaas_service.get_pix_qrcode(payment.asaas_payment_id)
        return Response({
            "payment_id": str(payment.id),
            "asaas_payment_id": payment.asaas_payment_id,
            "value": str(payment.value),
            "due_date": payment.due_date,
            "encodedImage": pix_data.get("encodedImage"),
            "payload": pix_data.get("payload"),
            "expirationDate": pix_data.get("expirationDate"),
        })
