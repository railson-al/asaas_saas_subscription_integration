from decimal import Decimal
from unittest.mock import patch

import requests
from django.db import DatabaseError
from django.test import override_settings
from django.urls import resolve, reverse_lazy
from rest_framework.test import APIClient

from ..models import Customer, Payment, Subscription
from ..services import events
from ..views import SubscribeView
from ..views.subscriptions import logger as subscribe_logger

from .helpers import (
    CPF, WEBHOOK_TOKEN, AuthenticatedAPITestCase, WebhookMixin, asaas_payment, days, make_payment, make_plan,
    make_subscription,
)


@override_settings(ASAAS_WEBHOOK_TOKEN=WEBHOOK_TOKEN)
class SubscribeViewTests(WebhookMixin, AuthenticatedAPITestCase):
    url = reverse_lazy('subscribe')

    def subscribe(self, **overrides):
        body = {
            'plan_id': str(self.plan.id), 'billing_type': 'PIX', 'cycle': 'MONTHLY', 'cpf_cnpj': CPF, **overrides,
        }
        return self.client.post(self.url, body, format='json')

    def make_previous(self, status='ACTIVE', asaas_id='sub_old'):
        if asaas_id:
            self.asaas.subscriptions[asaas_id] = {'id': asaas_id}
        return make_subscription(
            user=self.user, plan=make_plan(name='Old'), status=status, asaas_subscription_id=asaas_id,
        )

    def remote_value(self):
        return self.asaas.called('POST', '/subscriptions')[0][2]['json']['value']

    def test_requires_authentication(self):
        # 401 or 403, depending on the authentication classes of the project.
        self.assertIn(APIClient().post(self.url, {}, format='json').status_code, (401, 403))
        self.assertEqual(self.asaas.calls, [])

    def test_missing_fields(self):
        response = self.client.post(self.url, {'plan_id': str(self.plan.id)}, format='json')

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['error'], 'Invalid input.')
        self.assertEqual(set(response.data['fields']), {'billing_type', 'cycle', 'cpf_cnpj'})
        self.assertEqual(self.asaas.calls, [])

    def test_invalid_input_never_reaches_asaas(self):
        """Bug 3: cycle="monthly" or junk was charged the yearly price."""
        for field, value in (
            ('cycle', 'monthly'), ('cycle', 'junk'), ('cycle', 'WEEKLY'), ('cycle', ['MONTHLY']),
            ('billing_type', 'pix'), ('billing_type', 'BOLETO'), ('plan_id', 'not-a-uuid'),
            ('cpf_cnpj', '123'), ('cpf_cnpj', '1234567890A'), ('cpf_cnpj', '12ABC34501DEAB'), ('cpf_cnpj', ''),
        ):
            with self.subTest(field, value=value):
                response = self.subscribe(**{field: value})
                self.assertEqual(response.status_code, 400)
                self.assertEqual(list(response.data['fields']), [field])
        self.assertEqual(self.asaas.calls, [])

    def test_document_is_sent_without_punctuation(self):
        for document, expected in (
            ('123.456.789-09', '12345678909'),
            ('12.345.678/0001-95', '12345678000195'),
            ('12.ABC.345/01DE-35', '12ABC34501DE35'),
        ):
            with self.subTest(document):
                self.assertEqual(self.subscribe(cpf_cnpj=document).status_code, 201)
                self.assertEqual(next(iter(self.asaas.customers.values()))['cpfCnpj'], expected)

    def test_unknown_plan(self):
        response = self.subscribe(plan_id='00000000-0000-0000-0000-000000000000')

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.data, {'error': 'Plan not found.'})

    def test_pix_subscription_is_pending_and_returns_the_first_charge(self):
        response = self.subscribe()

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['pix']['payload'], 'pix-code')
        self.assertTrue(response.data['invoice_url'].startswith('https://'))
        subscription = Subscription.objects.get(user=self.user)
        self.assertEqual(subscription.status, 'PENDING')
        self.assertEqual(subscription.asaas_subscription_id, response.data['asaas_subscription_id'])
        payment = Payment.objects.get()
        self.assertEqual((payment.user, payment.subscription), (self.user, subscription))
        self.assertEqual(payment.value, Decimal('29.90'))
        self.assertEqual(self.remote_value(), 29.9)

    def test_yearly_card_subscription_uses_yearly_price_and_replaces_old_one(self):
        self.make_previous(asaas_id=None)

        response = self.subscribe(billing_type='CREDIT_CARD', cycle='YEARLY')

        self.assertEqual(response.status_code, 201)
        self.assertNotIn('pix', response.data)
        self.assertIn('invoice_url', response.data)
        self.assertEqual(Subscription.objects.get(user=self.user).plan, self.plan)
        self.assertEqual(self.remote_value(), 290.0)
        self.assertEqual(Payment.objects.get().status, 'PENDING')

    def test_changing_plan_cancels_previous_subscription_in_asaas(self):
        old = self.make_previous()
        old_payment = make_payment(self.user, 'pay_old', subscription=old, status='RECEIVED')

        response = self.subscribe()

        self.assertEqual(response.status_code, 201)
        self.assertEqual(self.asaas.canceled, ['sub_old'])
        new = Subscription.objects.get(user=self.user)
        self.assertEqual(new.asaas_subscription_id, response.data['asaas_subscription_id'])
        self.assertEqual(new.status, 'PENDING')
        old_payment.refresh_from_db()
        self.assertIsNone(old_payment.subscription)

    def test_failed_cancel_of_previous_subscription_undoes_the_new_one(self):
        self.make_previous()
        self.asaas.failures['DELETE', '/subscriptions/sub_old'] = (500, 'secret detail')

        response = self.subscribe()

        self.assertEqual(response.status_code, 503)
        self.assertEqual(len(self.asaas.canceled), 1)
        self.assertNotEqual(self.asaas.canceled, ['sub_old'])
        subscription = Subscription.objects.get(user=self.user)
        self.assertEqual((subscription.asaas_subscription_id, subscription.status), ('sub_old', 'ACTIVE'))

    def test_failed_undo_is_logged_and_keeps_the_original_error(self):
        self.make_previous()
        self.asaas.failures['DELETE', '/subscriptions'] = (500, 'down')

        with self.assertLogs(subscribe_logger, 'ERROR') as logs:
            self.assertEqual(self.subscribe().status_code, 503)

        self.assertIn('cancel it manually', logs.output[0])

    def test_previous_subscription_already_gone_in_asaas(self):
        self.make_previous()
        del self.asaas.subscriptions['sub_old']

        self.assertEqual(self.subscribe().status_code, 201)

    def test_previously_canceled_subscription_is_not_canceled_again(self):
        self.make_previous(status='CANCELED')

        self.assertEqual(self.subscribe().status_code, 201)
        self.assertEqual(self.asaas.canceled, [])

    def test_subscription_created_before_a_timeout_is_adopted(self):
        self.asaas.create_response = requests.Timeout('late')

        response = self.subscribe()

        self.assertEqual(response.status_code, 201)
        subscription = Subscription.objects.get()
        self.assertEqual([subscription.asaas_subscription_id], list(self.asaas.subscriptions))
        remote = self.asaas.subscriptions[subscription.asaas_subscription_id]
        self.assertEqual(remote['externalReference'], str(subscription.pk))

    def test_repeating_an_active_subscription_is_refused_before_calling_asaas(self):
        subscription = make_subscription(user=self.user, plan=self.plan, billing_type='PIX', status='ACTIVE')

        response = self.subscribe()

        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.data), ['error'])
        self.assertEqual(self.asaas.calls, [])
        self.assertEqual(Subscription.objects.get(), subscription)

    def test_any_difference_from_the_active_subscription_is_accepted(self):
        for change in ({'cycle': 'YEARLY'}, {'billing_type': 'CREDIT_CARD'}, {'plan_id': str(make_plan().id)}):
            with self.subTest(change):
                Subscription.objects.all().delete()
                make_subscription(
                    user=self.user, plan=self.plan, billing_type='PIX', status='ACTIVE', asaas_subscription_id=None,
                )
                self.assertEqual(self.subscribe(**change).status_code, 201)

    def test_same_plan_can_be_subscribed_again_after_it_ended(self):
        for status in ('PENDING', 'PAST_DUE', 'CANCELED', 'EXPIRED'):
            with self.subTest(status):
                Subscription.objects.all().delete()
                make_subscription(
                    user=self.user, plan=self.plan, billing_type='PIX', status=status, asaas_subscription_id=None,
                )
                self.assertEqual(self.subscribe().status_code, 201)

    def test_customer_is_reused(self):
        self.subscribe()
        self.subscribe()

        self.assertEqual(len(self.asaas.customers), 1)
        self.assertEqual(Customer.objects.count(), 1)

    def test_asaas_failure_saves_nothing_and_hides_the_reason(self):
        for asaas_status, expected in ((500, 503), (400, 400)):
            with self.subTest(asaas_status):
                self.asaas.failures['POST', '/subscriptions'] = (asaas_status, 'secret detail')
                response = self.subscribe()
                self.assertEqual(response.status_code, expected)
                self.assertEqual(list(response.data), ['error'])
                self.assertNotIn('secret detail', response.content.decode())
        self.assertFalse(Subscription.objects.exists())

    def test_qr_code_failure_still_returns_201(self):
        payment_paths = ('/payments', '/subscriptions')  # the QR code itself, then the list of charges
        for path in payment_paths:
            with self.subTest(path):
                self.asaas.failures = {('GET', path): (500, 'down')}
                response = self.subscribe()
                self.assertEqual(response.status_code, 201)
                self.assertNotIn('pix', response.data)
                self.assertTrue(Subscription.objects.filter(pk=response.data['subscription_id']).exists())

    def test_first_of_several_charges_is_returned(self):
        original = self.asaas.create_subscriptions

        def with_next_month(body):
            subscription = original(body)
            later = asaas_payment('pay_later', subscription['id'], due=days(30), billingType='PIX')
            self.asaas.payments = {'pay_later': later, **self.asaas.payments}
            return subscription

        self.asaas.create_subscriptions = with_next_month

        response = self.subscribe()

        self.assertNotIn('pay_later', response.data['invoice_url'])
        self.assertEqual(Payment.objects.count(), 2)
        pending = self.client.get(reverse_lazy('pending_pix'))
        self.assertEqual(pending.data['due_date'], days(0))

    def test_webhook_created_before_the_first_charge_is_saved(self):
        """Bug 5: the webhook inserted the payment first and the view failed with IntegrityError."""
        original = self.asaas.route

        def route(method, path, body):
            response = original(method, path, body)
            if path.endswith('/payments') and method == 'GET':
                self.send('PAYMENT_CREATED', response.json()['data'][0])
            return response

        self.asaas.route = route

        self.assertEqual(self.subscribe().status_code, 201)
        self.assertEqual(Payment.objects.count(), 1)

    def test_webhook_before_the_subscription_row_is_replayed(self):
        """Bug 5: events that arrived before the local subscription were dropped."""
        original = self.asaas.create_subscriptions

        def create_and_notify(body):
            subscription = original(body)
            charge = next(iter(self.asaas.payments.values()))
            self.send('PAYMENT_CREATED', charge)
            self.send('PAYMENT_CONFIRMED', charge)
            return subscription

        self.asaas.create_subscriptions = create_and_notify

        self.assertEqual(self.subscribe(billing_type='CREDIT_CARD').status_code, 201)

        self.assertEqual(Subscription.objects.get().status, 'ACTIVE')
        self.assertEqual(Payment.objects.get().status, 'CONFIRMED')

    def test_replay_failure_does_not_break_the_response(self):
        original = self.asaas.create_subscriptions

        def create_and_notify(body):
            subscription = original(body)
            self.send('PAYMENT_CONFIRMED', next(iter(self.asaas.payments.values())))
            return subscription

        self.asaas.create_subscriptions = create_and_notify

        # The first call is the webhook itself, the second one is the replay.
        with patch.object(events, 'process_event', side_effect=[None, DatabaseError('boom')]):
            with self.assertLogs(events.logger, 'ERROR'):
                self.assertEqual(self.subscribe().status_code, 201)

    def test_conflict_undoes_the_new_subscription(self):
        """Another request replaced the subscription while this one was talking to Asaas."""
        previous = self.make_previous()
        original = self.asaas.create_subscriptions

        def create_and_replace(body):
            previous.delete()
            make_subscription(user=self.user, plan=self.plan, asaas_subscription_id='sub_winner')
            return original(body)

        self.asaas.create_subscriptions = create_and_replace

        response = self.subscribe()

        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.data), ['error'])
        self.assertEqual(Subscription.objects.get().asaas_subscription_id, 'sub_winner')
        self.assertEqual(len(self.asaas.canceled), 2)
        self.assertNotIn('sub_winner', self.asaas.canceled)

    def test_other_database_error_undoes_the_new_subscription(self):
        self.client.raise_request_exception = False
        with patch.object(SubscribeView, 'swap', side_effect=DatabaseError('down')):
            response = self.subscribe()

        self.assertEqual(response.status_code, 500)
        self.assertEqual(len(self.asaas.canceled), 1)

    def test_view_is_not_wrapped_by_atomic_requests(self):
        for url in (self.url, reverse_lazy('pay')):
            self.assertEqual(resolve(str(url)).func._non_atomic_requests, {'default'})


class SubscriptionStatusViewTests(AuthenticatedAPITestCase):
    def test_without_subscription(self):
        response = self.client.get(reverse_lazy('subscription_status'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, {'status': 'no_subscription'})

    def test_with_subscription(self):
        make_subscription(user=self.user, status='ACTIVE')

        response = self.client.get(reverse_lazy('subscription_status'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['status'], 'ACTIVE')
