import itertools
from datetime import timedelta
from decimal import Decimal
from unittest.mock import MagicMock, patch
from urllib.parse import urlparse

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse_lazy
from django.utils import timezone
from rest_framework.test import APIClient

from ..models import Payment, Plan, Subscription
from ..services import asaas_service

CPF = '123.456.789-09'
WEBHOOK_URL = reverse_lazy('webhook_asaas')
WEBHOOK_TOKEN = 'a-webhook-token-with-at-least-32-characters'

_event_ids = itertools.count(1)


def days(offset):
    return timezone.localdate() + timedelta(days=offset)


def make_user(username='buyer', **extra):
    return get_user_model().objects.create_user(username=username, email=f'{username}@example.com', **extra)


def make_plan(name='Pro Plan', monthly='29.90', yearly='290.00', features=None):
    return Plan.objects.create(
        name=name,
        monthly_price=Decimal(monthly),
        yearly_price=Decimal(yearly),
        features=features if features is not None else {'max_projects': 5},
    )


def make_subscription(user=None, plan=None, **extra):
    fields = {
        'asaas_subscription_id': 'sub_1', 'billing_type': 'CREDIT_CARD', 'cycle': 'MONTHLY', 'status': 'PENDING',
        'next_due_date': days(0), **extra,
    }
    return Subscription.objects.create(user=user or make_user(), plan=plan or make_plan(), **fields)


def make_payment(user, asaas_id='pay_1', **extra):
    fields = {'value': Decimal('29.90'), 'billing_type': 'PIX', 'status': 'PENDING', 'due_date': days(0), **extra}
    return Payment.objects.create(user=user, asaas_payment_id=asaas_id, **fields)


def asaas_payment(payment_id='pay_1', subscription='sub_1', due=None, **extra):
    """A payment object as Asaas sends it, with fields we must not store."""
    return {
        'object': 'payment', 'id': payment_id, 'subscription': subscription, 'customer': 'cus_1',
        'value': 29.9, 'billingType': 'CREDIT_CARD', 'status': 'PENDING', 'deleted': False,
        'dueDate': (due or days(0)).isoformat(), 'invoiceUrl': f'https://asaas.test/i/{payment_id}',
        'creditCard': {'creditCardToken': 'card-token'}, **extra,
    }


def asaas_event(name, payment=None, **extra):
    body = {'id': f'evt_{next(_event_ids)}', 'event': name, 'dateCreated': '2026-12-01 10:00:00', **extra}
    if payment is not None:
        body['payment'] = payment
    return body


class FakeAsaas:
    """Stands in for requests.request and keeps just enough state for the tests."""

    def __init__(self):
        self.calls = []
        self.failures = {}  # (method, path prefix) -> (status, body) or an exception
        self.customers = {}
        self.subscriptions = {}
        self.payments = {}
        self.canceled = []
        self.create_response = None  # (status, body) or an exception, sent after the object was created
        self.ids = itertools.count(1)

    def __call__(self, method, url, **kwargs):
        path = urlparse(url).path.removeprefix('/v3')
        self.calls.append((method, path, kwargs))
        for (failing_method, prefix), failure in self.failures.items():
            if method == failing_method and path.startswith(prefix):
                if isinstance(failure, Exception):
                    raise failure
                return self.response(*failure)
        if method == 'GET' and path in ('/payments', '/subscriptions'):
            return self.response(200, {'data': self.search(path, kwargs['params']), 'hasMore': False})
        response = self.route(method, path, kwargs.get('json'))
        if self.create_response and method == 'POST' and path != '/customers':
            if isinstance(self.create_response, Exception):
                raise self.create_response
            return self.response(*self.create_response)
        return response

    def search(self, path, params):
        items = getattr(self, path.strip('/')).values()
        return [item for item in items if item.get('externalReference') == params['externalReference']]

    def response(self, status, body):
        return MagicMock(status_code=status, text=str(body), json=MagicMock(return_value=body))

    def route(self, method, path, body):
        resource, _, rest = path.strip('/').partition('/')
        if method == 'POST':
            return self.response(200, getattr(self, f'create_{resource}')(body))
        object_id, _, child = rest.partition('/')
        store = getattr(self, resource)
        if object_id not in store:
            return self.response(404, {})
        if child == 'pixQrCode':
            return self.response(200, {'encodedImage': 'img', 'payload': 'pix-code', 'expirationDate': 'x'})
        if child == 'payments':
            items = [p for p in self.payments.values() if p['subscription'] == object_id]
            return self.response(200, {'data': items, 'hasMore': False})
        if method == 'DELETE':
            self.canceled.append(object_id)
            store[object_id]['deleted'] = True
        elif method == 'PUT':
            store[object_id].update(body)
        return self.response(200, store[object_id])

    def create_customers(self, body):
        customer = {'id': f'cus_{next(self.ids)}', **body}
        self.customers[customer['id']] = customer
        return customer

    def create_payments(self, body):
        payment = asaas_payment(f'pay_{next(self.ids)}', None, **body)
        self.payments[payment['id']] = payment
        return payment

    def create_subscriptions(self, body):
        subscription = {'id': f'sub_{next(self.ids)}', 'status': 'ACTIVE', 'deleted': False, **body}
        self.subscriptions[subscription['id']] = subscription
        charge = asaas_payment(
            f'pay_{next(self.ids)}', subscription['id'],
            value=body['value'], billingType=body['billingType'], dueDate=body['nextDueDate'],
        )
        self.payments[charge['id']] = charge
        return subscription

    def called(self, method, prefix):
        return [call for call in self.calls if call[0] == method and call[1].startswith(prefix)]

    def patch(self):
        return patch.object(asaas_service.requests, 'request', self)


class FakeAsaasMixin:
    def setUp(self):
        super().setUp()
        self.asaas = FakeAsaas()
        patcher = self.asaas.patch()
        patcher.start()
        self.addCleanup(patcher.stop)


class AuthenticatedAPITestCase(FakeAsaasMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.user = make_user()
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.plan = make_plan()


class WebhookMixin:
    """Posts events the way Asaas does. Needs ASAAS_WEBHOOK_TOKEN=WEBHOOK_TOKEN."""

    def post_event(self, body, token=WEBHOOK_TOKEN):
        client = APIClient(raise_request_exception=False)
        headers = {'asaas-access-token': token} if token is not None else {}
        return client.post(WEBHOOK_URL, data=body, format='json', headers=headers)

    def send(self, name, payment=None, **extra):
        response = self.post_event(asaas_event(name, payment, **extra))
        self.assertEqual(response.status_code, 200)
        return response
