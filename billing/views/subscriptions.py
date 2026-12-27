import logging

from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.decorators import method_decorator
from rest_framework import status
from rest_framework.exceptions import NotFound
from rest_framework.response import Response

from ..models import Customer, Plan, Subscription
from ..serializers import SubscribeInputSerializer, SubscriptionSerializer
from ..services import asaas_service
from ..services.events import replay_events
from ..services.state import apply_remote_payment
from .base import BillingAPIView, Conflict, SubscriptionChanged, charge_details

logger = logging.getLogger(__name__)


class SubscriptionStatusView(BillingAPIView):
    def get(self, request):
        subscription = getattr(request.user, 'subscription', None)
        if not subscription:
            return Response({"status": "no_subscription"}, status=status.HTTP_200_OK)
        return Response(SubscriptionSerializer(subscription).data)


# The local row must be committed before replay_events runs, even with ATOMIC_REQUESTS.
@method_decorator(transaction.non_atomic_requests, name='dispatch')
class SubscribeView(BillingAPIView):
    def post(self, request):
        data = self.validate(SubscribeInputSerializer)
        plan = Plan.objects.filter(pk=data['plan_id']).first()
        if plan is None:
            raise NotFound('Plan not found.')

        previous = Subscription.objects.filter(user=request.user).first()
        new = Subscription(
            user=request.user, plan=plan, billing_type=data['billing_type'], cycle=data['cycle'],
            next_due_date=timezone.localdate(),
        )
        if self.is_already_active(previous, new):
            raise Conflict('You already have this subscription.')

        new.asaas_subscription_id = self.create_remote(new, data['cpf_cnpj'])
        self.cancel_previous(previous, new)
        self.save_or_undo(previous, new)

        charge = self.record_first_charge(new)
        replay_events(subscription_id=new.asaas_subscription_id)
        return Response({
            "message": "Subscription created successfully",
            "subscription_id": new.id,
            "asaas_subscription_id": new.asaas_subscription_id,
            **(charge_details(charge, new.billing_type) if charge else {}),
        }, status=status.HTTP_201_CREATED)

    def is_already_active(self, previous, new):
        """Replacing it with an identical one would charge the customer again for the same period."""
        if previous is None or previous.status != Subscription.Status.ACTIVE:
            return False
        return all(
            getattr(previous, field) == getattr(new, field) for field in ('plan_id', 'cycle', 'billing_type')
        )

    def create_remote(self, new, cpf_cnpj):
        remote = asaas_service.create_subscription(
            customer_id=asaas_service.ensure_customer(new.user, cpf_cnpj),
            billing_type=new.billing_type,
            value=new.plan.price_for(new.cycle),
            cycle=new.cycle,
            next_due_date=new.next_due_date,
            external_reference=new.pk,
            description=f"Subscription to {new.plan.name} ({new.cycle})",
        )
        return remote['id']

    def cancel_previous(self, previous, new):
        """
        Without this, a customer who changes plans is billed for both. If the
        cancel fails, undo the new subscription and keep the old one as it was.
        """
        if not previous or not previous.asaas_subscription_id:
            return
        if previous.status == Subscription.Status.CANCELED:
            return
        try:
            asaas_service.cancel_subscription(previous.asaas_subscription_id)
        except asaas_service.AsaasAPIException as exc:
            if exc.asaas_status == 404:
                return  # already gone in Asaas
            self.undo_remote(new)
            raise

    def save_or_undo(self, previous, new):
        try:
            self.swap(previous, new)
        except (SubscriptionChanged, IntegrityError) as exc:
            self.undo_remote(new)
            raise SubscriptionChanged() from exc
        except Exception:
            self.undo_remote(new)
            raise

    @transaction.atomic
    def swap(self, previous, new):
        # The customer row is the per-user lock: locking the user row could
        # deadlock with a webhook inserting a payment, which references the user.
        Customer.objects.select_for_update().get(user=new.user)
        current = Subscription.objects.select_for_update().filter(user=new.user).first()
        if (current and current.pk) != (previous and previous.pk):
            raise SubscriptionChanged()
        # A new row instead of an update, so payments of the old subscription
        # do not count for the new one.
        if current:
            current.delete()
        new.save(force_insert=True)

    def undo_remote(self, new):
        try:
            asaas_service.cancel_subscription(new.asaas_subscription_id)
        except asaas_service.AsaasAPIException:
            logger.error('Asaas subscription %s has no local row; cancel it manually', new.asaas_subscription_id)

    def record_first_charge(self, new):
        """Save the charges Asaas already generated and return the first one, if available."""
        try:
            charges = asaas_service.get_subscription_payments(new.asaas_subscription_id)
        except asaas_service.AsaasAPIException:
            return None  # the subscription exists; webhooks and the sync command bring the charge
        for charge in charges:
            apply_remote_payment(charge)
        return min(charges, key=lambda charge: charge.get('dueDate') or '', default=None)
