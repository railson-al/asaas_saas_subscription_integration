from datetime import date
from decimal import Decimal
from unittest.mock import MagicMock

import requests
from django.contrib.auth.base_user import AbstractBaseUser
from django.db import models
from django.test import SimpleTestCase, TestCase, override_settings

from ..checks import check_asaas_settings
from ..models import Customer
from ..services import asaas_service
from ..services.asaas_service import AsaasAPIException

from .helpers import CPF, FakeAsaasMixin, asaas_payment, make_user


class EmailUser(AbstractBaseUser):
    """A custom user model without username, first_name or last_name."""
    contact = models.EmailField(unique=True)
    USERNAME_FIELD = 'contact'
    EMAIL_FIELD = 'contact'

    class Meta:
        app_label = 'billing_tests'
        managed = False


class RequestTests(FakeAsaasMixin, SimpleTestCase):
    @override_settings(ASAAS_API_URL='https://asaas.test/v3/', ASAAS_API_KEY='key', ASAAS_REQUEST_TIMEOUT=5)
    def test_sends_credentials_user_agent_and_timeout(self):
        self.asaas.payments['pay_1'] = {'id': 'pay_1'}

        self.assertEqual(asaas_service.get_payment('pay_1'), {'id': 'pay_1'})

        method, path, kwargs = self.asaas.calls[0]
        self.assertEqual((method, path), ('GET', '/payments/pay_1'))
        self.assertEqual(kwargs['headers']['access_token'], 'key')
        self.assertTrue(kwargs['headers']['User-Agent'])
        self.assertEqual(kwargs['timeout'], 5)

    def create_payment(self):
        return asaas_service.create_payment(
            'cus_1', 'PIX', Decimal('10'), date(2026, 12, 20), external_reference='local-id',
        )

    def assertFails(self, failure, status_code):
        self.asaas.failures['POST', '/payments'] = failure
        with self.assertLogs(asaas_service.logger, 'ERROR') as logs:
            with self.assertRaises(AsaasAPIException) as ctx:
                self.create_payment()
        self.assertEqual(ctx.exception.status_code, status_code)
        self.assertNotIn('secret detail', str(ctx.exception.detail))
        return logs.output[0]

    def test_errors_are_logged_and_the_message_is_generic(self):
        for asaas_status, expected in ((400, 400), (401, 503), (404, 503), (429, 503), (500, 503)):
            with self.subTest(asaas_status):
                self.assertIn('secret detail', self.assertFails((asaas_status, 'secret detail'), expected))

    def test_network_error(self):
        self.assertFails(requests.Timeout('secret detail'), 503)

    def test_success_without_usable_json(self):
        self.assertFails((200, ['a list']), 503)
        self.assertFails((200, {'no': 'id'}), 503)
        html = MagicMock(status_code=200, json=MagicMock(side_effect=ValueError))
        self.asaas.response = lambda *args: html
        self.assertFails((200, '<html>'), 503)

    def test_ambiguous_create_failure_adopts_the_created_object(self):
        for failure in (requests.Timeout('late'), (502, 'bad gateway'), (200, {'no': 'id'})):
            with self.subTest(failure):
                self.asaas.payments.clear()
                self.asaas.create_response = failure
                self.assertEqual(self.create_payment()['id'], next(iter(self.asaas.payments)))

    def test_ambiguous_create_failure_without_the_object_is_looked_up_once(self):
        self.assertFails(requests.Timeout('late'), 503)

        lookups = self.asaas.called('GET', '/payments')
        self.assertEqual([call[2]['params'] for call in lookups], [{'externalReference': 'local-id'}])

    def test_object_with_another_reference_is_never_adopted(self):
        self.asaas.search = lambda path, params: [asaas_payment('pay_of_someone_else', externalReference='other')]

        self.assertFails(requests.Timeout('late'), 503)

    def test_failed_lookup_keeps_the_original_error(self):
        self.asaas.failures['GET', '/payments'] = (400, 'secret detail')

        self.assertFails(requests.Timeout('late'), 503)

    def test_rejected_create_is_not_looked_up(self):
        self.assertFails((400, 'secret detail'), 400)
        self.assertFails((429, 'secret detail'), 503)

        self.assertEqual(self.asaas.called('GET', '/payments'), [])

    def test_update_subscription_uses_put(self):
        self.asaas.subscriptions['sub_1'] = {'id': 'sub_1'}

        asaas_service.update_subscription('sub_1', Decimal('10'), 'MONTHLY', date(2026, 12, 20))

        self.assertEqual(self.asaas.calls[0][0], 'PUT')

    def test_subscription_payments_follow_the_pagination(self):
        pages = [{'data': [{'id': 1}, {'id': 2}], 'hasMore': True}, {'data': [{'id': 3}], 'hasMore': False}]
        offsets = []

        def route(method, path, body):
            offsets.append(self.asaas.calls[-1][2]['params']['offset'])
            return self.asaas.response(200, pages[len(offsets) - 1])

        self.asaas.route = route

        self.assertEqual([p['id'] for p in asaas_service.get_subscription_payments('sub_1')], [1, 2, 3])
        self.assertEqual(offsets, [0, 2])


class EnsureCustomerTests(FakeAsaasMixin, TestCase):
    def test_customer_is_created_once_and_then_updated(self):
        user = make_user()

        first = asaas_service.ensure_customer(user, '12345678909')
        second = asaas_service.ensure_customer(user, '98765432100')

        self.assertEqual(first, second)
        self.assertEqual(Customer.objects.get(user=user).asaas_customer_id, first)
        self.assertEqual(len(self.asaas.called('POST', '/customers')), 1)
        self.assertEqual(self.asaas.customers[first]['cpfCnpj'], '98765432100')

    def test_customer_missing_in_asaas_is_created_again(self):
        user = make_user()
        Customer.objects.create(user=user, asaas_customer_id='cus_gone')

        with self.assertLogs(asaas_service.logger, 'ERROR'):
            customer_id = asaas_service.ensure_customer(user, CPF)

        self.assertNotEqual(customer_id, 'cus_gone')
        self.assertEqual(Customer.objects.get(user=user).asaas_customer_id, customer_id)

    def test_other_errors_keep_the_stored_customer(self):
        user = make_user()
        Customer.objects.create(user=user, asaas_customer_id='cus_1')
        self.asaas.failures['PUT', '/customers'] = (500, 'down')

        with self.assertLogs(asaas_service.logger, 'ERROR'), self.assertRaises(AsaasAPIException):
            asaas_service.ensure_customer(user, CPF)

        self.assertEqual(self.asaas.called('POST', '/customers'), [])

    def test_cpf_is_not_stored(self):
        self.assertEqual(
            {field.name for field in Customer._meta.fields},
            {'id', 'user', 'asaas_customer_id', 'created_at', 'updated_at'},
        )

    def test_name_and_email_of_the_default_user(self):
        user = make_user(first_name='Ana', last_name='Lima')
        self.assertEqual(
            asaas_service._customer_payload(user, '1'),
            {'name': 'Ana Lima', 'cpfCnpj': '1', 'email': 'buyer@example.com'},
        )
        self.assertEqual(asaas_service._customer_payload(make_user('nameless'), '1')['name'], 'nameless')

    def test_user_model_without_username(self):
        self.assertEqual(
            asaas_service._customer_payload(EmailUser(contact='ana@example.com'), '1'),
            {'name': 'ana@example.com', 'cpfCnpj': '1', 'email': 'ana@example.com'},
        )


class SettingsCheckTests(SimpleTestCase):
    def ids(self):
        return [warning.id for warning in check_asaas_settings(None)]

    @override_settings(ASAAS_API_KEY='', ASAAS_WEBHOOK_TOKEN='short', ASAAS_API_URL='https://sandbox.asaas.com/api/v3')
    def test_bad_settings_are_reported(self):
        self.assertEqual(self.ids(), ['billing.W001', 'billing.W002', 'billing.W003'])

    @override_settings(
        ASAAS_API_KEY='key', ASAAS_WEBHOOK_TOKEN='x' * 32, ASAAS_API_URL='https://api-sandbox.asaas.com/v3',
    )
    def test_good_settings(self):
        self.assertEqual(self.ids(), [])
