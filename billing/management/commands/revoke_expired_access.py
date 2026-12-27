from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from ... import conf
from ...models import Subscription


class Command(BaseCommand):
    help = 'Revokes access for active subscriptions that are past their grace period'

    def add_arguments(self, parser):
        parser.add_argument(
            '--grace-period',
            type=int,
            help='Grace period in days (default: the ASAAS_GRACE_PERIOD_DAYS setting)',
        )

    def handle(self, *args, **options):
        grace_period = options['grace_period']
        if grace_period is None:
            grace_period = conf.get('GRACE_PERIOD_DAYS')
        cutoff_date = timezone.localdate() - timedelta(days=grace_period)

        count = Subscription.objects.filter(
            status=Subscription.Status.ACTIVE, next_due_date__lt=cutoff_date,
        ).update(status=Subscription.Status.PAST_DUE, updated_at=timezone.now())

        self.stdout.write(self.style.SUCCESS(f'Revoked access for {count} expired subscriptions.'))
