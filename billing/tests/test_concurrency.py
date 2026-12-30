"""Real threads and row locks. SQLite has no SELECT ... FOR UPDATE, so this needs PostgreSQL."""
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from django.db import connection, transaction
from django.test import TransactionTestCase, override_settings, skipUnlessDBFeature
from django.urls import reverse
from rest_framework.test import APIClient

from ..models import Payment, Subscription, WebhookEvent
from ..services.state import apply_payment

from .helpers import (
    CPF, WEBHOOK_TOKEN, FakeAsaasMixin, WebhookMixin, asaas_event, asaas_payment, make_plan, make_subscription,
    make_user,
)

TIMEOUT = 20


def run_together(*functions):
    """Start every function at the same time, each with its own connection, and return the results."""
    barrier = threading.Barrier(len(functions))

    def run(function):
        try:
            barrier.wait(TIMEOUT)
            return function()
        finally:
            connection.close()

    with ThreadPoolExecutor(len(functions)) as pool:
        return [future.result(TIMEOUT) for future in [pool.submit(run, function) for function in functions]]


@skipUnlessDBFeature('has_select_for_update')
@override_settings(ASAAS_WEBHOOK_TOKEN=WEBHOOK_TOKEN)
class ConcurrencyTests(FakeAsaasMixin, WebhookMixin, TransactionTestCase):
    rounds = 10

    def subscribe(self, user, plan):
        client = APIClient()
        client.force_authenticate(user)
        return client.post(reverse('subscribe'), {
            'plan_id': str(plan.id), 'billing_type': 'CREDIT_CARD', 'cycle': 'MONTHLY', 'cpf_cnpj': CPF,
        }, format='json').status_code

    def test_same_payment_applied_by_two_threads(self):
        for number in range(self.rounds):
            subscription = make_subscription(
                user=make_user(f'user{number}'), asaas_subscription_id=f'sub_{number}',
            )
            payment = asaas_payment(f'pay_{number}', f'sub_{number}')

            run_together(lambda: apply_payment(payment, 'PENDING'), lambda: apply_payment(payment, 'CONFIRMED'))

            subscription.refresh_from_db()
            self.assertEqual(subscription.status, 'ACTIVE')
            self.assertEqual(Payment.objects.get(asaas_payment_id=f'pay_{number}').status, 'CONFIRMED')

    def test_one_off_payment_inserted_by_two_threads(self):
        user = make_user()
        for number in range(self.rounds):
            payment = asaas_payment(f'pay_{number}', None)
            run_together(
                lambda: apply_payment(payment, 'PENDING', user=user),
                lambda: apply_payment(payment, 'CONFIRMED', user=user),
            )
            self.assertEqual(Payment.objects.get(asaas_payment_id=f'pay_{number}').status, 'CONFIRMED')

    def test_older_status_waits_for_the_newer_one_and_is_ignored(self):
        user = make_user()
        payment = asaas_payment(subscription=None)
        apply_payment(payment, 'PENDING', user=user)
        received_applied = threading.Event()

        def receive():
            with transaction.atomic():
                apply_payment(payment, 'RECEIVED')
                received_applied.set()
                time.sleep(0.5)  # keep the lock while the other thread tries to read the row

        def confirm():
            received_applied.wait(TIMEOUT)
            apply_payment(payment, 'CONFIRMED')

        run_together(receive, confirm)

        self.assertEqual(Payment.objects.get().status, 'RECEIVED')

    def test_same_event_delivered_twice_at_once(self):
        make_subscription()
        event = asaas_event('PAYMENT_CONFIRMED', asaas_payment())

        responses = run_together(lambda: self.post_event(event), lambda: self.post_event(event))

        self.assertEqual([response.status_code for response in responses], [200, 200])
        self.assertEqual(WebhookEvent.objects.count(), 1)
        self.assertEqual(Payment.objects.count(), 1)

    def test_webhooks_racing_with_subscribe(self):
        """Bug 5, with the events delivered while the view is still running."""
        plan = make_plan()
        created = threading.Event()
        charges = []
        original = self.asaas.create_subscriptions

        def create_and_signal(body):
            subscription = original(body)
            charges.append(list(self.asaas.payments.values())[-1])
            created.set()
            return subscription

        self.asaas.create_subscriptions = create_and_signal

        def deliver():
            created.wait(TIMEOUT)
            return [
                self.post_event(asaas_event(name, charges[-1])).status_code
                for name in ('PAYMENT_CREATED', 'PAYMENT_CONFIRMED')
            ]

        for number in range(self.rounds):
            created.clear()
            user = make_user(f'user{number}')

            status, deliveries = run_together(lambda: self.subscribe(user, plan), deliver)

            self.assertEqual((status, deliveries), (201, [200, 200]))
            self.assertEqual(Subscription.objects.get(user=user).status, 'ACTIVE')
            self.assertEqual(Payment.objects.get(user=user).status, 'CONFIRMED')
        self.assertFalse(WebhookEvent.objects.filter(processed_at=None).exists())

    def test_two_subscribe_requests_keep_one_subscription(self):
        user, plan = make_user(), make_plan()
        both_created = threading.Barrier(2)
        original = self.asaas.create_subscriptions

        def create_together(body):
            subscription = original(body)
            both_created.wait(TIMEOUT)
            return subscription

        self.asaas.create_subscriptions = create_together

        statuses = run_together(lambda: self.subscribe(user, plan), lambda: self.subscribe(user, plan))

        self.assertEqual(sorted(statuses), [201, 409])
        winner = Subscription.objects.get().asaas_subscription_id
        self.assertEqual(self.asaas.canceled, [key for key in self.asaas.subscriptions if key != winner])

    def test_changing_plan_while_a_payment_of_the_old_one_arrives(self):
        plan = make_plan()
        for number in range(self.rounds):
            user = make_user(f'user{number}')
            old_id = f'old_{number}'
            self.asaas.subscriptions[old_id] = {'id': old_id}
            make_subscription(user=user, plan=plan, asaas_subscription_id=old_id)
            event = asaas_event('PAYMENT_CONFIRMED', asaas_payment(f'old_pay_{number}', old_id))

            status, delivery = run_together(lambda: self.subscribe(user, plan), lambda: self.post_event(event))

            self.assertEqual((status, delivery.status_code), (201, 200))
            subscription = Subscription.objects.get(user=user)
            self.assertNotEqual(subscription.asaas_subscription_id, old_id)
            self.assertEqual(subscription.status, 'PENDING')
