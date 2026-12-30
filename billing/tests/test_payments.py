from decimal import Decimal
from unittest.mock import patch

import requests
from django.test import override_settings
from django.urls import reverse_lazy
from rest_framework import serializers
from rest_framework.test import APIRequestFactory, force_authenticate

from ..models import Payment, Plan
from ..views import PaymentView

from .helpers import (
    CPF, WEBHOOK_TOKEN, AuthenticatedAPITestCase, WebhookMixin, days, make_payment, make_user,
)


@override_settings(ASAAS_WEBHOOK_TOKEN=WEBHOOK_TOKEN)
class PaymentViewTests(WebhookMixin, AuthenticatedAPITestCase):
    url = reverse_lazy('pay')

    def pay(self, **overrides):
        body = {'value': '150.00', 'billing_type': 'PIX', 'cpf_cnpj': CPF, **overrides}
        return self.client.post(self.url, {k: v for k, v in body.items() if v is not None}, format='json')

    def test_missing_fields(self):
        response = self.client.post(self.url, {'value': '10.00'}, format='json')

        self.assertEqual(response.status_code, 400)
        self.assertEqual(set(response.data['fields']), {'billing_type', 'cpf_cnpj'})
        self.assertEqual(list(self.pay(value=None).data['fields']), ['value'])

    def test_invalid_input_never_reaches_asaas(self):
        """Bug 4: -5 and "FOO" were accepted."""
        for field, value in (
            ('value', -5), ('value', 0), ('value', '0.001'), ('value', '1.999'), ('value', 'NaN'),
            ('value', 'FOO'), ('value', '123456789.00'), ('billing_type', 'FOO'), ('billing_type', 'pix'),
        ):
            with self.subTest(field, value=value):
                response = self.pay(**{field: value})
                self.assertEqual(response.status_code, 400)
                self.assertEqual(list(response.data['fields']), [field])
        self.assertEqual(self.asaas.calls, [])
        self.assertFalse(Payment.objects.exists())

    def test_pix_payment_returns_qr_code(self):
        response = self.pay()

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['pix']['payload'], 'pix-code')
        self.assertIn('invoice_url', response.data)
        payment = Payment.objects.get(asaas_payment_id=response.data['asaas_payment_id'])
        self.assertEqual((payment.user, payment.subscription, payment.status), (self.user, None, 'PENDING'))
        self.assertEqual(payment.value, Decimal('150.00'))

    def test_qr_code_failure_still_returns_201(self):
        self.asaas.failures['GET', '/payments'] = (500, 'down')

        response = self.pay()

        self.assertEqual(response.status_code, 201)
        self.assertNotIn('pix', response.data)

    def test_payment_created_before_a_timeout_is_adopted(self):
        self.asaas.create_response = requests.Timeout('late')

        response = self.pay()

        self.assertEqual(response.status_code, 201)
        payment = Payment.objects.get()
        self.assertEqual([payment.asaas_payment_id], list(self.asaas.payments))
        self.assertEqual(self.asaas.payments[payment.asaas_payment_id]['externalReference'], str(payment.pk))

    def test_asaas_error_is_generic(self):
        self.asaas.failures['POST', '/payments'] = (400, 'secret detail')

        response = self.pay()

        self.assertEqual(response.status_code, 400)
        self.assertNotIn('secret detail', response.content.decode())

    def test_webhook_before_the_local_row_is_replayed(self):
        original = self.asaas.create_payments

        def create_and_notify(body):
            charge = original(body)
            self.send('PAYMENT_CREATED', charge)
            self.send('PAYMENT_CONFIRMED', charge)
            return charge

        self.asaas.create_payments = create_and_notify

        self.assertEqual(self.pay(billing_type='CREDIT_CARD').status_code, 201)
        self.assertEqual(Payment.objects.get().status, 'CONFIRMED')

    def test_get_amount_can_be_overridden(self):
        with patch.object(PaymentView, 'get_amount', return_value=Decimal('42.00')):
            self.assertEqual(self.pay(value=None).status_code, 201)

        self.assertEqual(Payment.objects.get().value, Decimal('42.00'))


class PlanChoiceSerializer(serializers.Serializer):
    plan_id = serializers.PrimaryKeyRelatedField(queryset=Plan.objects.all())


class FixedPriceView(PaymentView):
    """The get_amount example of the README, with a plan as the product."""

    def get_amount(self, request, data):
        return self.validate(PlanChoiceSerializer)['plan_id'].monthly_price


class FixedPriceViewTests(AuthenticatedAPITestCase):
    def pay(self, plan_id):
        body = {'value': '0.01', 'billing_type': 'PIX', 'cpf_cnpj': CPF, 'plan_id': plan_id}
        request = APIRequestFactory().post('/', body, format='json')
        force_authenticate(request, self.user)
        return FixedPriceView.as_view()(request)

    def test_the_server_sets_the_price(self):
        self.assertEqual(self.pay(str(self.plan.pk)).status_code, 201)
        self.assertEqual(Payment.objects.get().value, Decimal('29.90'))

    def test_unknown_product_uses_the_standard_error(self):
        for plan_id in ('junk', '00000000-0000-0000-0000-000000000000', None):
            with self.subTest(plan_id):
                response = self.pay(plan_id)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(list(response.data['fields']), ['plan_id'])
        self.assertEqual(self.asaas.calls, [])


class PendingPixViewTests(AuthenticatedAPITestCase):
    url = reverse_lazy('pending_pix')

    def add(self, asaas_id, offset, user=None, status='PENDING'):
        self.asaas.payments[asaas_id] = {'id': asaas_id}
        make_payment(user or self.user, asaas_id, due_date=days(offset), status=status)

    def test_no_pending_payment(self):
        self.assertEqual(self.client.get(self.url).status_code, 404)

    def test_returns_the_oldest_unpaid_pix_of_this_user(self):
        self.add('pay_other', -9, user=make_user('other'))
        self.add('pay_paid', -8, status='RECEIVED')
        self.add('pay_canceled', -7, status='CANCELED')
        self.add('pay_next_month', 30)
        self.add('pay_now', 0)

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['asaas_payment_id'], 'pay_now')
        self.assertEqual(response.data['payload'], 'pix-code')

    def test_overdue_charge_comes_before_the_next_one(self):
        self.add('pay_overdue', -5, status='OVERDUE')
        self.add('pay_next', 25)

        self.assertEqual(self.client.get(self.url).data['asaas_payment_id'], 'pay_overdue')

    def test_asaas_error_is_generic(self):
        self.add('pay_now', 0)
        self.asaas.failures['GET', '/payments'] = (500, 'secret detail')

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 503)
        self.assertNotIn('secret detail', response.content.decode())
