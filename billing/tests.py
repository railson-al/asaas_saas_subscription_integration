from datetime import date, timedelta
from decimal import Decimal
from io import StringIO
from unittest.mock import MagicMock, patch

import requests
from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from .models import Payment, Plan, Subscription
from .permissions import check_feature_limit
from .services import asaas_service

WEBHOOK_URL = '/api/billing/webhooks/asaas/'
WEBHOOK_TOKEN = 'secret-token'


def make_plan(name='Pro Plan', monthly='29.90', yearly='290.00', features=None):
    return Plan.objects.create(
        name=name,
        monthly_price=Decimal(monthly),
        yearly_price=Decimal(yearly),
        features=features if features is not None else {'max_projects': 5},
    )


class BillingModelTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='password')
        self.plan = make_plan()

    def test_plan_str(self):
        self.assertEqual(str(self.plan), 'Pro Plan')

    def test_feature_limit_check(self):
        Subscription.objects.create(
            user=self.user, plan=self.plan, billing_type='CREDIT_CARD', cycle='MONTHLY', status='ACTIVE'
        )

        self.assertTrue(check_feature_limit(self.user, 'max_projects', 3))
        self.assertFalse(check_feature_limit(self.user, 'max_projects', 5))
        self.assertFalse(check_feature_limit(self.user, 'max_projects', 10))

    def test_feature_limit_unlimited_and_missing(self):
        plan = make_plan(name='Unlimited', features={'max_projects': -1})
        Subscription.objects.create(user=self.user, plan=plan, billing_type='PIX', cycle='MONTHLY', status='ACTIVE')

        self.assertTrue(check_feature_limit(self.user, 'max_projects', 1000))
        self.assertFalse(check_feature_limit(self.user, 'max_users', 0))

    def test_feature_limit_without_subscription(self):
        self.assertFalse(check_feature_limit(self.user, 'max_projects', 0))


@override_settings(ASAAS_WEBHOOK_TOKEN=WEBHOOK_TOKEN)
class BillingWebhookTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='testuser2', password='password')
        self.plan = make_plan(name='Basic Plan', monthly='9.90', yearly='90.00', features={'max_projects': 1})
        self.subscription = Subscription.objects.create(
            user=self.user,
            plan=self.plan,
            asaas_subscription_id='sub_123',
            billing_type='PIX',
            cycle='MONTHLY',
            status='PENDING',
        )

    def post_event(self, payload, token=WEBHOOK_TOKEN):
        headers = {'HTTP_ASAAS_ACCESS_TOKEN': token} if token is not None else {}
        return self.client.post(WEBHOOK_URL, data=payload, content_type='application/json', **headers)

    def make_payment(self, asaas_id='pay_123', status='PENDING'):
        return Payment.objects.create(
            user=self.user, asaas_payment_id=asaas_id, value=Decimal('9.90'),
            billing_type='PIX', status=status, due_date=date.today(),
        )

    def test_payment_received_activates_subscription(self):
        payment = self.make_payment()
        response = self.post_event({'event': 'PAYMENT_RECEIVED', 'payment': {'id': 'pay_123', 'subscription': 'sub_123'}})

        self.assertEqual(response.status_code, 200)
        self.subscription.refresh_from_db()
        payment.refresh_from_db()
        self.assertEqual(self.subscription.status, 'ACTIVE')
        self.assertEqual(payment.status, 'RECEIVED')

    def test_rejects_missing_token(self):
        response = self.post_event({'event': 'PAYMENT_RECEIVED', 'payment': {'subscription': 'sub_123'}}, token=None)

        self.assertEqual(response.status_code, 401)
        self.subscription.refresh_from_db()
        self.assertEqual(self.subscription.status, 'PENDING')

    def test_rejects_wrong_token(self):
        response = self.post_event({'event': 'PAYMENT_RECEIVED', 'payment': {'subscription': 'sub_123'}}, token='wrong')

        self.assertEqual(response.status_code, 401)
        self.subscription.refresh_from_db()
        self.assertEqual(self.subscription.status, 'PENDING')

    @override_settings(ASAAS_WEBHOOK_TOKEN='')
    def test_rejects_everything_when_no_token_is_configured(self):
        response = self.post_event({'event': 'PAYMENT_RECEIVED', 'payment': {'subscription': 'sub_123'}}, token='')

        self.assertEqual(response.status_code, 401)

    def test_payment_created_is_idempotent(self):
        payload = {
            'event': 'PAYMENT_CREATED',
            'payment': {
                'id': 'pay_new', 'subscription': 'sub_123', 'value': 9.9,
                'billingType': 'PIX', 'dueDate': '2026-12-20',
            },
        }

        first = self.post_event(payload)
        second = self.post_event(payload)

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        payments = Payment.objects.filter(asaas_payment_id='pay_new')
        self.assertEqual(payments.count(), 1)
        payment = payments.get()
        self.assertEqual(payment.user, self.user)
        self.assertEqual(payment.status, 'PENDING')
        self.assertEqual(payment.due_date, date(2026, 12, 20))

    def test_payment_created_for_unknown_subscription_is_ignored(self):
        payload = {'event': 'PAYMENT_CREATED', 'payment': {'id': 'pay_x', 'subscription': 'sub_unknown', 'dueDate': '2026-12-20'}}

        response = self.post_event(payload)

        self.assertEqual(response.status_code, 200)
        self.assertFalse(Payment.objects.filter(asaas_payment_id='pay_x').exists())

    def test_payment_overdue_and_refunded(self):
        overdue = self.make_payment('pay_overdue')
        refunded = self.make_payment('pay_refunded', status='RECEIVED')

        self.post_event({'event': 'PAYMENT_OVERDUE', 'payment': {'id': 'pay_overdue'}})
        self.post_event({'event': 'PAYMENT_REFUNDED', 'payment': {'id': 'pay_refunded'}})

        overdue.refresh_from_db()
        refunded.refresh_from_db()
        self.assertEqual(overdue.status, 'OVERDUE')
        self.assertEqual(refunded.status, 'REFUNDED')

    def test_subscription_canceled(self):
        response = self.post_event({'event': 'SUBSCRIPTION_CANCELED', 'subscription': {'id': 'sub_123'}})

        self.assertEqual(response.status_code, 200)
        self.subscription.refresh_from_db()
        self.assertEqual(self.subscription.status, 'CANCELED')

    def test_unknown_event_is_acknowledged(self):
        response = self.post_event({'event': 'CUSTOMER_UPDATED'})

        self.assertEqual(response.status_code, 200)


class AuthenticatedAPITestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='buyer', password='password', email='buyer@example.com')
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.plan = make_plan()


@patch('billing.views.subscriptions.asaas_service')
class SubscribeViewTests(AuthenticatedAPITestCase):
    url = '/api/billing/subscribe/'

    def configure(self, service):
        service.AsaasAPIException = asaas_service.AsaasAPIException
        service.create_customer.return_value = 'cus_1'
        service.create_subscription.return_value = {'id': 'sub_1'}
        service.get_subscription_payments.return_value = {'data': [{'id': 'pay_1'}]}
        service.get_pix_qrcode.return_value = {'encodedImage': 'img', 'payload': 'pix-code'}

    def test_requires_authentication(self, service):
        response = APIClient().post(self.url, {}, format='json')

        self.assertEqual(response.status_code, 401)
        service.create_customer.assert_not_called()

    def test_missing_fields(self, service):
        response = self.client.post(self.url, {'plan_id': str(self.plan.id)}, format='json')

        self.assertEqual(response.status_code, 400)
        service.create_customer.assert_not_called()

    def test_pix_subscription_creates_pending_subscription_and_first_charge(self, service):
        self.configure(service)

        response = self.client.post(self.url, {
            'plan_id': str(self.plan.id), 'billing_type': 'PIX', 'cycle': 'MONTHLY', 'cpf_cnpj': '12345678909',
        }, format='json')

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['asaas_subscription_id'], 'sub_1')
        self.assertEqual(response.data['pix']['payload'], 'pix-code')
        sub = Subscription.objects.get(user=self.user)
        self.assertEqual(sub.status, 'PENDING')
        self.assertEqual(sub.asaas_subscription_id, 'sub_1')
        payment = Payment.objects.get(user=self.user)
        self.assertEqual(payment.asaas_payment_id, 'pay_1')
        self.assertEqual(payment.value, Decimal('29.90'))
        service.create_customer.assert_called_once_with(self.user, cpf_cnpj='12345678909')
        self.assertEqual(service.create_subscription.call_args.kwargs['value'], Decimal('29.90'))

    def test_yearly_card_subscription_uses_yearly_price_and_replaces_old_one(self, service):
        self.configure(service)
        old_plan = make_plan(name='Old', monthly='5.00', yearly='50.00')
        Subscription.objects.create(user=self.user, plan=old_plan, billing_type='PIX', cycle='MONTHLY', status='ACTIVE')

        response = self.client.post(self.url, {
            'plan_id': str(self.plan.id), 'billing_type': 'CREDIT_CARD', 'cycle': 'YEARLY', 'cpf_cnpj': '12345678909',
        }, format='json')

        self.assertEqual(response.status_code, 201)
        self.assertNotIn('pix', response.data)
        self.assertEqual(Subscription.objects.filter(user=self.user).count(), 1)
        self.assertEqual(Subscription.objects.get(user=self.user).plan, self.plan)
        self.assertEqual(service.create_subscription.call_args.kwargs['value'], Decimal('290.00'))
        service.get_pix_qrcode.assert_not_called()
        self.assertFalse(Payment.objects.exists())

    def test_changing_plan_cancels_previous_subscription_in_asaas(self, service):
        self.configure(service)
        service.create_subscription.return_value = {'id': 'sub_new'}
        old_plan = make_plan(name='Old', monthly='5.00', yearly='50.00')
        Subscription.objects.create(user=self.user, plan=old_plan, billing_type='CREDIT_CARD', cycle='MONTHLY',
                                    status='ACTIVE', asaas_subscription_id='sub_old')

        response = self.client.post(self.url, {
            'plan_id': str(self.plan.id), 'billing_type': 'CREDIT_CARD', 'cycle': 'MONTHLY', 'cpf_cnpj': '12345678909',
        }, format='json')

        self.assertEqual(response.status_code, 201)
        service.cancel_subscription.assert_called_once_with('sub_old')
        self.assertEqual(Subscription.objects.get(user=self.user).asaas_subscription_id, 'sub_new')

    def test_failed_cancel_of_previous_subscription_undoes_the_new_one(self, service):
        self.configure(service)
        service.create_subscription.return_value = {'id': 'sub_new'}
        service.cancel_subscription.side_effect = [asaas_service.AsaasAPIException(detail='down'), None]
        old_plan = make_plan(name='Old', monthly='5.00', yearly='50.00')
        Subscription.objects.create(user=self.user, plan=old_plan, billing_type='CREDIT_CARD', cycle='MONTHLY',
                                    status='ACTIVE', asaas_subscription_id='sub_old')

        response = self.client.post(self.url, {
            'plan_id': str(self.plan.id), 'billing_type': 'CREDIT_CARD', 'cycle': 'MONTHLY', 'cpf_cnpj': '12345678909',
        }, format='json')

        self.assertEqual(response.status_code, 503)
        self.assertEqual([c.args[0] for c in service.cancel_subscription.call_args_list], ['sub_old', 'sub_new'])
        sub = Subscription.objects.get(user=self.user)
        self.assertEqual(sub.asaas_subscription_id, 'sub_old')
        self.assertEqual(sub.status, 'ACTIVE')

    def test_previously_canceled_subscription_is_not_canceled_again(self, service):
        self.configure(service)
        old_plan = make_plan(name='Old', monthly='5.00', yearly='50.00')
        Subscription.objects.create(user=self.user, plan=old_plan, billing_type='PIX', cycle='MONTHLY',
                                    status='CANCELED', asaas_subscription_id='sub_old')

        response = self.client.post(self.url, {
            'plan_id': str(self.plan.id), 'billing_type': 'PIX', 'cycle': 'MONTHLY', 'cpf_cnpj': '12345678909',
        }, format='json')

        self.assertEqual(response.status_code, 201)
        service.cancel_subscription.assert_not_called()

    def test_asaas_failure_returns_503_and_saves_nothing(self, service):
        self.configure(service)
        service.create_customer.side_effect = asaas_service.AsaasAPIException(detail='down')

        response = self.client.post(self.url, {
            'plan_id': str(self.plan.id), 'billing_type': 'PIX', 'cycle': 'MONTHLY', 'cpf_cnpj': '12345678909',
        }, format='json')

        self.assertEqual(response.status_code, 503)
        self.assertFalse(Subscription.objects.exists())


@patch('billing.views.payments.asaas_service')
class PaymentViewTests(AuthenticatedAPITestCase):
    url = '/api/billing/pay/'

    def test_missing_fields(self, service):
        response = self.client.post(self.url, {'value': '10.00'}, format='json')

        self.assertEqual(response.status_code, 400)

    def test_pix_payment_returns_qr_code(self, service):
        service.create_customer.return_value = 'cus_1'
        service.create_payment.return_value = {'id': 'pay_once'}
        service.get_pix_qrcode.return_value = {'payload': 'pix-code'}

        response = self.client.post(self.url, {
            'value': '150.00', 'billing_type': 'PIX', 'cpf_cnpj': '12345678909',
        }, format='json')

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['pix']['payload'], 'pix-code')
        payment = Payment.objects.get(asaas_payment_id='pay_once')
        self.assertEqual(payment.user, self.user)
        self.assertEqual(payment.value, Decimal('150.00'))
        service.get_pix_qrcode.assert_called_once_with('pay_once')


@patch('billing.views.pix.asaas_service')
class PendingPixViewTests(AuthenticatedAPITestCase):
    url = '/api/billing/pix/pending/'

    def test_no_pending_payment(self, service):
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 404)

    def test_returns_latest_pending_pix_of_this_user(self, service):
        service.get_pix_qrcode.return_value = {'encodedImage': 'img', 'payload': 'pix-code', 'expirationDate': 'x'}
        other = User.objects.create_user(username='other', password='password')
        Payment.objects.create(user=other, asaas_payment_id='pay_other', value=1, billing_type='PIX',
                               status='PENDING', due_date=date.today() + timedelta(days=5))
        Payment.objects.create(user=self.user, asaas_payment_id='pay_old', value=1, billing_type='PIX',
                               status='PENDING', due_date=date.today() - timedelta(days=1))
        Payment.objects.create(user=self.user, asaas_payment_id='pay_new', value=1, billing_type='PIX',
                               status='PENDING', due_date=date.today())

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['asaas_payment_id'], 'pay_new')
        self.assertEqual(response.data['payload'], 'pix-code')


class SubscriptionStatusViewTests(AuthenticatedAPITestCase):
    def test_without_subscription(self):
        response = self.client.get('/api/billing/me/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, {'status': 'no_subscription'})

    def test_with_subscription(self):
        Subscription.objects.create(user=self.user, plan=self.plan, billing_type='PIX', cycle='MONTHLY', status='ACTIVE')

        response = self.client.get('/api/billing/me/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['status'], 'ACTIVE')


class PlanPermissionTests(TestCase):
    url = '/api/billing/plans/'
    new_plan = {'name': 'Team', 'monthly_price': '99.00', 'yearly_price': '990.00', 'features': {}}

    def setUp(self):
        make_plan()

    def test_anyone_can_list_plans(self):
        response = APIClient().get(self.url)

        self.assertEqual(response.status_code, 200)

    def test_regular_user_cannot_create_plan(self):
        client = APIClient()
        client.force_authenticate(User.objects.create_user(username='user', password='password'))

        response = client.post(self.url, self.new_plan, format='json')

        self.assertEqual(response.status_code, 403)
        self.assertFalse(Plan.objects.filter(name='Team').exists())

    def test_staff_can_create_plan(self):
        client = APIClient()
        client.force_authenticate(User.objects.create_user(username='staff', password='password', is_staff=True))

        response = client.post(self.url, self.new_plan, format='json')

        self.assertEqual(response.status_code, 201)
        self.assertTrue(Plan.objects.filter(name='Team').exists())


class AsaasServiceTests(TestCase):
    @override_settings(ASAAS_API_URL='https://asaas.test/api/v3', ASAAS_API_KEY='key', ASAAS_REQUEST_TIMEOUT=5)
    @patch('billing.services.asaas_service.requests.request')
    def test_sends_api_key_and_timeout(self, request):
        request.return_value = MagicMock(status_code=200, json=MagicMock(return_value={'id': 'pay_1'}))

        result = asaas_service.get_payment('pay_1')

        self.assertEqual(result, {'id': 'pay_1'})
        args, kwargs = request.call_args
        self.assertEqual(args, ('GET', 'https://asaas.test/api/v3/payments/pay_1'))
        self.assertEqual(kwargs['headers']['access_token'], 'key')
        self.assertEqual(kwargs['timeout'], 5)

    @patch('billing.services.asaas_service.requests.request')
    def test_error_status_raises(self, request):
        request.return_value = MagicMock(status_code=400, text='invalid customer')

        with self.assertRaises(asaas_service.AsaasAPIException) as ctx:
            asaas_service.create_payment('cus_1', 'PIX', Decimal('10'), date(2026, 12, 20))

        self.assertIn('invalid customer', str(ctx.exception.detail))

    @patch('billing.services.asaas_service.requests.request', side_effect=requests.Timeout('timed out'))
    def test_network_error_raises(self, request):
        with self.assertRaises(asaas_service.AsaasAPIException):
            asaas_service.get_subscription('sub_1')


class ManagementCommandTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='cron', password='password')
        self.plan = make_plan()

    def test_revoke_expired_access_respects_grace_period(self):
        late = Subscription.objects.create(
            user=self.user, plan=self.plan, billing_type='PIX', cycle='MONTHLY', status='ACTIVE',
            next_due_date=date.today() - timedelta(days=5),
        )
        on_time_user = User.objects.create_user(username='ontime', password='password')
        on_time = Subscription.objects.create(
            user=on_time_user, plan=self.plan, billing_type='PIX', cycle='MONTHLY', status='ACTIVE',
            next_due_date=date.today() - timedelta(days=1),
        )

        call_command('revoke_expired_access', '--grace-period', '3', stdout=StringIO())

        late.refresh_from_db()
        on_time.refresh_from_db()
        self.assertEqual(late.status, 'PAST_DUE')
        self.assertEqual(on_time.status, 'ACTIVE')

    @patch('billing.management.commands.check_expired_pix.asaas_service')
    def test_check_expired_pix(self, service):
        expired = Payment.objects.create(user=self.user, asaas_payment_id='pay_exp', value=1, billing_type='PIX',
                                         status='PENDING', due_date=date.today())
        paid = Payment.objects.create(user=self.user, asaas_payment_id='pay_paid', value=1, billing_type='PIX',
                                      status='PENDING', due_date=date.today())
        service.get_payment.side_effect = lambda pid: {'status': 'OVERDUE' if pid == 'pay_exp' else 'RECEIVED'}

        call_command('check_expired_pix', stdout=StringIO())

        expired.refresh_from_db()
        paid.refresh_from_db()
        self.assertEqual(expired.status, 'CANCELED')
        self.assertEqual(paid.status, 'RECEIVED')


@patch('billing.management.commands.sync_asaas_subscriptions.asaas_service')
class SyncAsaasSubscriptionsTests(TestCase):
    def setUp(self):
        self.plan = make_plan()

    def make_sub(self, username, status, remote_id):
        user = User.objects.create_user(username=username, password='password')
        return Subscription.objects.create(user=user, plan=self.plan, billing_type='PIX', cycle='MONTHLY',
                                           status=status, asaas_subscription_id=remote_id)

    def sync(self, service, remote):
        service.AsaasAPIException = asaas_service.AsaasAPIException
        service.get_subscription.side_effect = lambda sid: remote[sid]
        call_command('sync_asaas_subscriptions', stdout=StringIO())

    def test_remote_active_does_not_activate_unpaid_subscription(self, service):
        pending = self.make_sub('p', 'PENDING', 'sub_p')
        past_due = self.make_sub('d', 'PAST_DUE', 'sub_d')

        self.sync(service, {'sub_p': {'status': 'ACTIVE'}, 'sub_d': {'status': 'ACTIVE'}})

        pending.refresh_from_db()
        past_due.refresh_from_db()
        self.assertEqual(pending.status, 'PENDING')
        self.assertEqual(past_due.status, 'PAST_DUE')

    def test_inactive_expired_and_deleted_map_to_local_statuses(self, service):
        inactive = self.make_sub('i', 'ACTIVE', 'sub_i')
        expired = self.make_sub('e', 'ACTIVE', 'sub_e')
        deleted = self.make_sub('x', 'PENDING', 'sub_x')

        self.sync(service, {
            'sub_i': {'status': 'INACTIVE'},
            'sub_e': {'status': 'EXPIRED'},
            'sub_x': {'status': 'ACTIVE', 'deleted': True},
        })

        for sub, expected in ((inactive, 'CANCELED'), (expired, 'EXPIRED'), (deleted, 'CANCELED')):
            sub.refresh_from_db()
            self.assertEqual(sub.status, expected)
            self.assertIn(sub.status, dict(Subscription.STATUS_CHOICES))

    def test_unknown_status_is_left_unchanged_and_due_date_is_updated(self, service):
        sub = self.make_sub('u', 'ACTIVE', 'sub_u')

        self.sync(service, {'sub_u': {'status': 'SOMETHING_NEW', 'nextDueDate': '2027-01-10'}})

        sub.refresh_from_db()
        self.assertEqual(sub.status, 'ACTIVE')
        self.assertEqual(str(sub.next_due_date), '2027-01-10')

    def test_api_error_skips_only_that_subscription(self, service):
        broken = self.make_sub('b', 'ACTIVE', 'sub_b')
        ok = self.make_sub('o', 'ACTIVE', 'sub_o')

        def fake(sid):
            if sid == 'sub_b':
                raise asaas_service.AsaasAPIException(detail='down')
            return {'status': 'INACTIVE'}

        service.AsaasAPIException = asaas_service.AsaasAPIException
        service.get_subscription.side_effect = fake
        call_command('sync_asaas_subscriptions', stdout=StringIO())

        broken.refresh_from_db()
        ok.refresh_from_db()
        self.assertEqual(broken.status, 'ACTIVE')
        self.assertEqual(ok.status, 'CANCELED')
