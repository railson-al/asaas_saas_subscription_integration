import logging

from django.core.management.base import BaseCommand

from billing.models import Subscription
from billing.services import asaas_service

logger = logging.getLogger(__name__)

# Asaas reports a subscription as ACTIVE, INACTIVE or EXPIRED, and marks removed
# ones with "deleted": true. ACTIVE only means the subscription exists; whether
# the customer has paid is decided by the payment webhooks, so it never changes
# the local status here.
REMOTE_TO_LOCAL_STATUS = {
    'INACTIVE': 'CANCELED',
    'EXPIRED': 'EXPIRED',
}


def local_status_for(remote_sub):
    if remote_sub.get('deleted'):
        return 'CANCELED'
    return REMOTE_TO_LOCAL_STATUS.get(remote_sub.get('status'))


class Command(BaseCommand):
    help = 'Syncs local subscriptions with Asaas API to catch missed webhooks'

    def handle(self, *args, **options):
        subs = (
            Subscription.objects
            .filter(status__in=['PENDING', 'ACTIVE', 'PAST_DUE'])
            .exclude(asaas_subscription_id__isnull=True)
            .exclude(asaas_subscription_id='')
        )
        count = 0
        for sub in subs:
            try:
                remote_sub = asaas_service.get_subscription(sub.asaas_subscription_id)
            except asaas_service.AsaasAPIException as e:
                logger.error("Failed to sync subscription %s: %s", sub.asaas_subscription_id, e)
                continue

            changed = False
            new_status = local_status_for(remote_sub)
            if new_status and sub.status != new_status:
                sub.status = new_status
                changed = True
            elif remote_sub.get('status') not in (None, 'ACTIVE', *REMOTE_TO_LOCAL_STATUS):
                logger.warning(
                    "Unknown Asaas status %r for subscription %s; left unchanged",
                    remote_sub.get('status'), sub.asaas_subscription_id,
                )

            next_due_date = remote_sub.get('nextDueDate')
            if next_due_date and str(sub.next_due_date) != next_due_date:
                sub.next_due_date = next_due_date
                changed = True

            if changed:
                sub.save()
                count += 1

        self.stdout.write(self.style.SUCCESS(f'Successfully synced {count} subscriptions.'))
