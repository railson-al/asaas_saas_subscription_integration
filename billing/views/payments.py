import uuid

from django.db import transaction
from django.utils import timezone
from django.utils.decorators import method_decorator
from rest_framework import status
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from ..models import Payment
from ..serializers import PaymentInputSerializer
from ..services import asaas_service
from ..services.events import replay_events
from ..services.state import apply_payment
from .base import BillingAPIView, charge_details


# The local row must be committed before replay_events runs, even with ATOMIC_REQUESTS.
@method_decorator(transaction.non_atomic_requests, name='dispatch')
class PaymentView(BillingAPIView):
    def get_amount(self, request, data):
        """
        The amount to charge. By default the client chooses it, which is only
        acceptable for open amounts such as donations or credits. To sell
        something with a price, override this and read the price on the server.
        """
        if 'value' not in data:
            raise ValidationError({'value': ['This field is required.']})
        return data['value']

    def post(self, request):
        data = self.validate(PaymentInputSerializer)
        amount = self.get_amount(request, data)

        payment_id = uuid.uuid4()  # also the reference that finds the charge in Asaas after a timeout
        charge = asaas_service.create_payment(
            customer_id=asaas_service.ensure_customer(request.user, data['cpf_cnpj']),
            billing_type=data['billing_type'],
            value=amount,
            due_date=timezone.localdate(),
            external_reference=payment_id,
            description=data['description'],
        )
        apply_payment(charge, Payment.Status.PENDING, user=request.user, local_id=payment_id)
        replay_events(payment_id=charge['id'])

        return Response({
            "payment_id": payment_id,
            "asaas_payment_id": charge['id'],
            **charge_details(charge, data['billing_type']),
        }, status=status.HTTP_201_CREATED)
