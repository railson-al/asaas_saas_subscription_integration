import logging
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from ...models import Subscription, WebhookEvent
from ...services import asaas_service
from ...services.events import replay_events
from ...services.state import apply_remote_payment, close_subscription

logger = logging.getLogger(__name__)

EVENT_RETENTION_DAYS = 90

# Asaas reports a subscription as ACTIVE, INACTIVE or EXPIRED, and marks removed
# ones with "deleted": true. ACTIVE only means the subscription exists; whether
# the customer has paid is decided by the payments, so it never changes the
# local status here.
REMOTE_TO_LOCAL_STATUS = {
    'INACTIVE': Subscription.Status.CANCELED,
    'EXPIRED': Subscription.Status.EXPIRED,
}


def local_status_for(remote_sub):
    if remote_sub.get('deleted'):
        return Subscription.Status.CANCELED
    return REMOTE_TO_LOCAL_STATUS.get(remote_sub.get('status'))


class Command(BaseCommand):
    help = 'Syncs local subscriptions and payments with Asaas to catch missed webhooks'

    def handle(self, *args, **options):
        asaas_ids = list(
            Subscription.objects
            .filter(status__in=['PENDING', 'ACTIVE', 'PAST_DUE'])
            .exclude(asaas_subscription_id__isnull=True)
            .exclude(asaas_subscription_id='')
            .values_list('asaas_subscription_id', flat=True)
        )
        synced = sum(self.sync(asaas_id) for asaas_id in asaas_ids)

        replay_events()
        cutoff = timezone.now() - timedelta(days=EVENT_RETENTION_DAYS)
        WebhookEvent.objects.filter(received_at__lt=cutoff).delete()

        self.stdout.write(self.style.SUCCESS(f'Synced {synced} of {len(asaas_ids)} subscriptions.'))

    def sync(self, asaas_id):
        try:
            remote_sub = asaas_service.get_subscription(asaas_id)
            remote_payments = asaas_service.get_subscription_payments(asaas_id)
        except asaas_service.AsaasAPIException:
            logger.error('Failed to sync subscription %s', asaas_id)
            return False

        new_status = local_status_for(remote_sub)
        if new_status:
            close_subscription(asaas_id, new_status)
        elif remote_sub.get('status') != 'ACTIVE':
            logger.warning(
                'Unknown Asaas status %r for subscription %s; left unchanged', remote_sub.get('status'), asaas_id,
            )
        # Newest first, so an unpaid charge is known before an older paid one could reactivate the subscription.
        for remote in sorted(remote_payments, key=lambda payment: payment.get('dueDate') or '', reverse=True):
            apply_remote_payment(remote)
        return True
