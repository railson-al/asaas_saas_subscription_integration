from django.core.management.base import BaseCommand

from ...models import BillingType, Payment
from ...services import asaas_service
from ...services.state import apply_remote_payment


class Command(BaseCommand):
    help = 'Checks pending Pix payments with Asaas and updates the ones that were paid, expired or deleted'

    def handle(self, *args, **options):
        payments = Payment.objects.filter(
            billing_type=BillingType.PIX, status=Payment.Status.PENDING, asaas_payment_id__isnull=False,
        )
        count = 0
        for payment in payments:
            try:
                remote = asaas_service.get_payment(payment.asaas_payment_id)
            except asaas_service.AsaasAPIException:
                continue  # already logged by the service; the next run tries again
            apply_remote_payment(remote)
            payment.refresh_from_db()
            count += payment.status != Payment.Status.PENDING

        self.stdout.write(self.style.SUCCESS(f'Updated {count} pending Pix payments.'))
