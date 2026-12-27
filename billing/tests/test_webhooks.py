from unittest.mock import patch

from django.db import DatabaseError
from django.test import TestCase, override_settings
from django.urls import resolve
from rest_framework.test import APIClient

from ..models import Payment, Subscription, WebhookEvent
from ..services import state
from ..services.events import logger as events_logger
from ..services.events import replay_events
from ..views.webhooks import logger as webhook_logger

from .helpers import (
    WEBHOOK_TOKEN, WEBHOOK_URL, WebhookMixin, asaas_event, asaas_payment, days, make_payment, make_plan,
    make_subscription, make_user,
)


@override_settings(ASAAS_WEBHOOK_TOKEN=WEBHOOK_TOKEN)
class WebhookTestCase(WebhookMixin, TestCase):
    def setUp(self):
        self.subscription = make_subscription()
        self.user = self.subscription.user

    def assertStatus(self, subscription_status, payment_status=None, payment_id='pay_1'):
        self.subscription.refresh_from_db()
        self.assertEqual(self.subscription.status, subscription_status)
        if payment_status:
            self.assertEqual(Payment.objects.get(asaas_payment_id=payment_id).status, payment_status)


class AuthenticationTests(WebhookTestCase):
    def test_wrong_or_missing_token_is_rejected(self):
        for token in (None, '', 'wrong', WEBHOOK_TOKEN + 'x', 'não'):
            with self.subTest(token):
                # Header values reach Django decoded as latin-1.
                header = token.encode().decode('latin-1') if token else token
                response = self.post_event(asaas_event('PAYMENT_RECEIVED', asaas_payment()), token=header)
                self.assertEqual(response.status_code, 401)
        self.assertStatus('PENDING')
        self.assertFalse(WebhookEvent.objects.exists())

    @override_settings(ASAAS_WEBHOOK_TOKEN='')
    def test_rejects_everything_when_no_token_is_configured(self):
        response = self.post_event(asaas_event('PAYMENT_RECEIVED', asaas_payment()), token='')

        self.assertEqual(response.status_code, 401)

    def test_view_is_not_wrapped_by_atomic_requests(self):
        self.assertEqual(resolve(str(WEBHOOK_URL)).func._non_atomic_requests, {'default'})


class PaymentEventTests(WebhookTestCase):
    def test_payment_received_activates_subscription(self):
        make_payment(self.user)

        self.send('PAYMENT_RECEIVED', asaas_payment())

        self.assertStatus('ACTIVE', 'RECEIVED')

    def test_payment_confirmed_activates_a_card_subscription(self):
        """Bug 1: card customers waited 32 days, until PAYMENT_RECEIVED."""
        self.send('PAYMENT_CREATED', asaas_payment())
        self.assertStatus('PENDING', 'PENDING')

        self.send('PAYMENT_CONFIRMED', asaas_payment())

        self.assertStatus('ACTIVE', 'CONFIRMED')

    def test_payment_created_is_idempotent(self):
        for event in (asaas_event('PAYMENT_CREATED', asaas_payment()), asaas_event('PAYMENT_CREATED', asaas_payment())):
            self.post_event(event)
            self.assertEqual(self.post_event(event).status_code, 200)

        payment = Payment.objects.get()
        self.assertEqual((payment.user, payment.status, payment.due_date), (self.user, 'PENDING', days(0)))

    def test_events_out_of_order(self):
        self.send('PAYMENT_RECEIVED', asaas_payment())
        self.send('PAYMENT_CONFIRMED', asaas_payment())
        self.send('PAYMENT_CREATED', asaas_payment())

        self.assertStatus('ACTIVE', 'RECEIVED')

    def test_payment_overdue_and_refunded(self):
        make_payment(self.user, 'pay_overdue')
        make_payment(self.user, 'pay_refunded', status='RECEIVED')

        self.send('PAYMENT_OVERDUE', asaas_payment('pay_overdue', None))
        self.send('PAYMENT_REFUNDED', asaas_payment('pay_refunded', None))

        self.assertStatus('PENDING', 'OVERDUE', 'pay_overdue')
        self.assertStatus('PENDING', 'REFUNDED', 'pay_refunded')

    def test_chargeback_lost(self):
        self.send('PAYMENT_CONFIRMED', asaas_payment())
        self.send('PAYMENT_CHARGEBACK_REQUESTED', asaas_payment())
        self.assertStatus('PAST_DUE', 'CHARGEBACK')

        self.send('PAYMENT_CHARGEBACK_DISPUTE', asaas_payment())
        self.send('PAYMENT_CONFIRMED', asaas_payment())  # late duplicate
        self.assertStatus('PAST_DUE', 'CHARGEBACK')

        self.send('PAYMENT_REFUNDED', asaas_payment())
        self.assertStatus('PAST_DUE', 'REFUNDED')

    def test_chargeback_won(self):
        self.send('PAYMENT_CONFIRMED', asaas_payment())
        self.send('PAYMENT_CHARGEBACK_REQUESTED', asaas_payment())
        self.send('PAYMENT_AWAITING_CHARGEBACK_REVERSAL', asaas_payment())

        self.assertStatus('ACTIVE', 'CONFIRMED')

    def test_deleted_and_restored(self):
        self.send('PAYMENT_CREATED', asaas_payment())
        self.send('PAYMENT_DELETED', asaas_payment())
        self.send('PAYMENT_CREATED', asaas_payment())  # late duplicate
        self.assertStatus('PENDING', 'CANCELED')

        self.send('PAYMENT_RESTORED', asaas_payment())
        self.assertStatus('PENDING', 'PENDING')

    def test_payment_updated_changes_value_and_due_date(self):
        self.send('PAYMENT_CREATED', asaas_payment())
        self.send('PAYMENT_UPDATED', asaas_payment(due=days(5), value=45.5))

        payment = Payment.objects.get()
        self.assertEqual((str(payment.value), payment.due_date), ('45.50', days(5)))

    def test_subscription_ended(self):
        for name in ('SUBSCRIPTION_DELETED', 'SUBSCRIPTION_INACTIVATED'):
            with self.subTest(name):
                Subscription.objects.update(status='ACTIVE')
                self.send(name, subscription={'id': 'sub_1'})
                self.assertStatus('CANCELED')

        self.send('PAYMENT_CONFIRMED', asaas_payment())
        self.assertStatus('CANCELED', 'CONFIRMED')

    def test_events_of_a_replaced_subscription_do_not_touch_the_new_one(self):
        self.send('PAYMENT_CONFIRMED', asaas_payment('pay_old', 'sub_1'))
        self.subscription.delete()
        self.subscription = make_subscription(user=self.user, plan=make_plan(), asaas_subscription_id='sub_new')

        self.send('PAYMENT_RECEIVED', asaas_payment('pay_old', 'sub_1'))
        self.send('PAYMENT_CONFIRMED', asaas_payment('pay_older', 'sub_1'))
        self.send('SUBSCRIPTION_DELETED', subscription={'id': 'sub_1'})

        self.assertStatus('PENDING', 'RECEIVED', 'pay_old')
        self.assertIsNone(Payment.objects.get(asaas_payment_id='pay_old').subscription)
        self.assertFalse(Payment.objects.filter(asaas_payment_id='pay_older').exists())
        self.assertEqual(self.subscription.next_due_date, days(0))


class DeliveryTests(WebhookTestCase):
    def test_unusable_messages_are_acknowledged_and_logged(self):
        bad_bodies = (
            ['not', 'an', 'object'],
            {},
            {'event': 7},
            asaas_event('PAYMENT_RECEIVED'),
            asaas_event('PAYMENT_RECEIVED', 'pay_1'),
            asaas_event('PAYMENT_RECEIVED', asaas_payment(id=None)),
            asaas_event('PAYMENT_RECEIVED', asaas_payment(dueDate='tomorrow')),
            asaas_event('PAYMENT_RECEIVED', asaas_payment(value='many')),
            asaas_event('PAYMENT_RECEIVED', asaas_payment(), id='x' * 300),
            asaas_event('SUBSCRIPTION_DELETED'),
            asaas_event('SUBSCRIPTION_DELETED', subscription={}),
        )
        for body in bad_bodies:
            with self.subTest(body), self.assertLogs(webhook_logger, 'ERROR'):
                self.assertEqual(self.post_event(body).status_code, 200)
        self.assertFalse(WebhookEvent.objects.exists())

    def test_body_that_is_not_json(self):
        for content_type in ('application/json', 'text/plain'):
            with self.subTest(content_type), self.assertLogs(webhook_logger, 'ERROR'):
                response = APIClient().post(
                    WEBHOOK_URL, data='{broken', content_type=content_type,
                    headers={'asaas-access-token': WEBHOOK_TOKEN},
                )
                self.assertEqual(response.status_code, 200)

    def test_unhandled_event_is_acknowledged_and_not_stored(self):
        self.send('CUSTOMER_UPDATED')
        self.send('SUBSCRIPTION_CREATED', subscription={'id': 'sub_1'})

        self.assertFalse(WebhookEvent.objects.exists())

    def test_stores_only_the_fields_it_uses(self):
        self.send('PAYMENT_CREATED', asaas_payment())

        event = WebhookEvent.objects.get()
        self.assertEqual(set(event.payload), {'id', 'subscription', 'value', 'dueDate', 'billingType'})
        self.assertIsNotNone(event.processed_at)
        self.assertEqual(event.asaas_created_at.isoformat(), '2026-12-01T13:00:00+00:00')

    def test_event_without_id_is_processed(self):
        self.post_event(asaas_event('PAYMENT_CONFIRMED', asaas_payment(), id=None))

        self.assertStatus('ACTIVE', 'CONFIRMED')

    def test_processed_duplicate_is_not_applied_again(self):
        event = asaas_event('PAYMENT_CONFIRMED', asaas_payment())
        self.post_event(event)
        with patch.object(state, 'apply_payment') as apply_payment:
            self.assertEqual(self.post_event(event).status_code, 200)

        apply_payment.assert_not_called()

    def test_processing_error_returns_500_and_the_retry_succeeds(self):
        """Bug 2: the exception was swallowed, Asaas got 200 and never retried."""
        event = asaas_event('PAYMENT_CONFIRMED', asaas_payment())
        with patch.object(state, 'apply_payment', side_effect=DatabaseError('deadlock')):
            self.assertEqual(self.post_event(event).status_code, 500)
        self.assertIsNone(WebhookEvent.objects.get().processed_at)
        self.assertStatus('PENDING')

        self.assertEqual(self.post_event(event).status_code, 200)

        self.assertIsNotNone(WebhookEvent.objects.get().processed_at)
        self.assertStatus('ACTIVE', 'CONFIRMED')

    def test_storing_error_returns_500(self):
        with patch.object(WebhookEvent.objects, 'get_or_create', side_effect=DatabaseError('down')):
            response = self.post_event(asaas_event('PAYMENT_CONFIRMED', asaas_payment()))

        self.assertEqual(response.status_code, 500)


class ReplayTests(WebhookTestCase):
    def setUp(self):
        super().setUp()
        self.subscription.delete()

    def subscribe(self):
        self.subscription = make_subscription(user=self.user, plan=make_plan())

    def test_event_before_the_local_row_is_kept_and_replayed(self):
        """Bug 5: events that arrived first were dropped."""
        self.send('PAYMENT_CREATED', asaas_payment())
        self.send('PAYMENT_CONFIRMED', asaas_payment())
        self.assertEqual(WebhookEvent.objects.filter(processed_at=None).count(), 2)
        self.assertFalse(Payment.objects.exists())

        self.subscribe()
        replay_events(subscription_id='sub_1')

        self.assertStatus('ACTIVE', 'CONFIRMED')
        self.assertFalse(WebhookEvent.objects.filter(processed_at=None).exists())

    def test_replay_follows_the_asaas_order(self):
        self.send('PAYMENT_RESTORED', asaas_payment(), dateCreated='2026-12-01 10:00:02')
        self.send('PAYMENT_DELETED', asaas_payment(), dateCreated='2026-12-01 10:00:01')

        self.subscribe()
        replay_events()

        self.assertStatus('PENDING', 'PENDING')

    def test_replay_is_limited_to_the_given_ids(self):
        self.send('PAYMENT_CREATED', asaas_payment('pay_1'))
        self.send('PAYMENT_CREATED', asaas_payment('pay_2'))

        self.subscribe()
        replay_events(payment_id='pay_2')

        self.assertEqual(Payment.objects.get().asaas_payment_id, 'pay_2')

    def test_one_failing_event_does_not_stop_the_others(self):
        self.send('PAYMENT_CONFIRMED', asaas_payment('pay_bad'))
        self.send('PAYMENT_CONFIRMED', asaas_payment('pay_good'))
        WebhookEvent.objects.filter(asaas_payment_id='pay_bad').update(payload={})

        self.subscribe()
        with self.assertLogs(events_logger, 'ERROR'):
            replay_events()

        self.assertStatus('ACTIVE', 'CONFIRMED', 'pay_good')
        self.assertEqual(WebhookEvent.objects.get(processed_at=None).asaas_payment_id, 'pay_bad')

    def test_unknown_one_off_payment_stays_unprocessed(self):
        self.send('PAYMENT_RECEIVED', asaas_payment('pay_other', None))

        self.assertIsNone(WebhookEvent.objects.get().processed_at)
        self.assertFalse(Payment.objects.filter(user=make_user('other')).exists())
