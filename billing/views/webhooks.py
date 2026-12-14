from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status
from rest_framework.permissions import AllowAny
from django.conf import settings
from billing.models import Subscription, Payment
import hmac
import logging

logger = logging.getLogger(__name__)

class WebhookView(APIView):
    permission_classes = [AllowAny]
    
    def post(self, request):
        token = request.headers.get('asaas-access-token') or ''
        expected = settings.ASAAS_WEBHOOK_TOKEN or ''
        if not token or not expected or not hmac.compare_digest(token, expected):
            return Response({"error": "Unauthorized"}, status=status.HTTP_401_UNAUTHORIZED)
            
        event = request.data.get('event')
        payment_data = request.data.get('payment', {})
        subscription_id = payment_data.get('subscription')
        payment_id = payment_data.get('id')
        
        try:
            if event == 'PAYMENT_CREATED':
                if subscription_id and payment_id:
                    sub = Subscription.objects.filter(asaas_subscription_id=subscription_id).first()
                    if sub:
                        # Asaas can deliver the same event more than once: create the payment only once.
                        _, created = Payment.objects.get_or_create(
                            asaas_payment_id=payment_id,
                            defaults={
                                'user': sub.user,
                                'value': payment_data.get('value', 0),
                                'billing_type': payment_data.get('billingType', sub.billing_type),
                                'status': 'PENDING',
                                'due_date': payment_data.get('dueDate'),
                            },
                        )
                        if not created:
                            logger.info(f"Payment {payment_id} already exists, skipping (idempotent)")

            elif event == 'PAYMENT_RECEIVED':
                if payment_id:
                    Payment.objects.filter(asaas_payment_id=payment_id).update(status='RECEIVED')
                if subscription_id:
                    sub = Subscription.objects.filter(asaas_subscription_id=subscription_id).first()
                    if sub:
                        sub.status = 'ACTIVE'
                        sub.save()
                        
            elif event == 'PAYMENT_OVERDUE':
                if payment_id:
                    Payment.objects.filter(asaas_payment_id=payment_id).update(status='OVERDUE')
                    
            elif event == 'PAYMENT_REFUNDED':
                if payment_id:
                    Payment.objects.filter(asaas_payment_id=payment_id).update(status='REFUNDED')
                    
            elif event == 'SUBSCRIPTION_CANCELED':
                sub_id = request.data.get('subscription', {}).get('id')
                if sub_id:
                    Subscription.objects.filter(asaas_subscription_id=sub_id).update(status='CANCELED')

        except Exception as e:
            logger.error(f"Webhook processing error: {e}")
            
        return Response({"status": "received"}, status=status.HTTP_200_OK)
