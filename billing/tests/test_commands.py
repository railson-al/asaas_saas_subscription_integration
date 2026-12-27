from datetime import timedelta
from io import StringIO

from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from ..models import Payment, WebhookEvent
from ..management.commands import sync_asaas_subscriptions
from ..services.state import apply_payment

from .helpers import FakeAsaasMixin, asaas_payment, days, make_payment, make_subscription, make_user


class RevokeExpiredAccessTests(TestCase):
    def status_after(self, *args, next_due_date):
        subscription = make_subscription(
            user=make_user(f'user{next_due_date}'), status='ACTIVE', next_due_date=next_due_date,
        )
        call_command('revoke_expired_access', *args, stdout=StringIO())
        subscription.refresh_from_db()
        return subscription.status

    def test_respects_grace_period(self):
        self.assertEqual(self.status_after('--grace-period', '3', next_due_date=days(-5)), 'PAST_DUE')
        self.assertEqual(self.status_after('--grace-period', '3', next_due_date=days(-1)), 'ACTIVE')

    @override_settings(ASAAS_GRACE_PERIOD_DAYS=10)
    def test_grace_period_defaults_to_the_setting(self):
        self.assertEqual(self.status_after(next_due_date=days(-10)), 'ACTIVE')
        self.assertEqual(self.status_after(next_due_date=days(-11)), 'PAST_DUE')

    def test_who_renewed_keeps_access_and_who_did_not_loses_it(self):
        renewed = make_subscription(user=make_user('renewed'), asaas_subscription_id='sub_a', status='ACTIVE')
        stopped = make_subscription(user=make_user('stopped'), asaas_subscription_id='sub_b', status='ACTIVE')
        for name in ('a', 'b'):
            apply_payment(asaas_payment(f'pay_{name}1', f'sub_{name}', due=days(-35)), 'RECEIVED')
            apply_payment(asaas_payment(f'pay_{name}2', f'sub_{name}', due=days(-5)), 'PENDING')
        apply_payment(asaas_payment('pay_a2', 'sub_a', due=days(-5)), 'CONFIRMED')
        apply_payment(asaas_payment('pay_b2', 'sub_b', due=days(-5)), 'OVERDUE')

        call_command('revoke_expired_access', stdout=StringIO())

        renewed.refresh_from_db()
        stopped.refresh_from_db()
        self.assertEqual(renewed.status, 'ACTIVE')
        self.assertEqual(stopped.status, 'PAST_DUE')


class CheckExpiredPixTests(FakeAsaasMixin, TestCase):
    def test_updates_payments_from_the_remote_status(self):
        user = make_user()
        remotes = {
            'pay_overdue': {'status': 'OVERDUE'},
            'pay_paid': {'status': 'RECEIVED'},
            'pay_deleted': {'status': 'PENDING', 'deleted': True},
            'pay_pending': {'status': 'PENDING'},
        }
        for asaas_id, remote in remotes.items():
            make_payment(user, asaas_id)
            self.asaas.payments[asaas_id] = asaas_payment(asaas_id, None, **remote)
        make_payment(user, 'pay_unknown')  # 404 in Asaas: skipped without stopping the others

        out = StringIO()
        call_command('check_expired_pix', stdout=out)

        self.assertEqual(dict(Payment.objects.values_list('asaas_payment_id', 'status')), {
            'pay_overdue': 'OVERDUE', 'pay_paid': 'RECEIVED', 'pay_deleted': 'CANCELED',
            'pay_pending': 'PENDING', 'pay_unknown': 'PENDING',
        })
        self.assertIn('Updated 3', out.getvalue())


class SyncAsaasSubscriptionsTests(FakeAsaasMixin, TestCase):
    def make_sub(self, status, asaas_id, remote=None):
        self.asaas.subscriptions[asaas_id] = {'id': asaas_id, **(remote or {'status': 'ACTIVE'})}
        return make_subscription(user=make_user(asaas_id), status=status, asaas_subscription_id=asaas_id)

    def sync(self):
        call_command('sync_asaas_subscriptions', stdout=StringIO())

    def assertStatuses(self, *expected):
        for subscription, status in expected:
            subscription.refresh_from_db()
            self.assertEqual(subscription.status, status)

    def test_remote_active_does_not_activate_unpaid_subscription(self):
        pending = self.make_sub('PENDING', 'sub_p')
        past_due = self.make_sub('PAST_DUE', 'sub_d')

        self.sync()

        self.assertStatuses((pending, 'PENDING'), (past_due, 'PAST_DUE'))

    def test_inactive_expired_and_deleted_map_to_local_statuses(self):
        inactive = self.make_sub('ACTIVE', 'sub_i', {'status': 'INACTIVE'})
        expired = self.make_sub('ACTIVE', 'sub_e', {'status': 'EXPIRED'})
        deleted = self.make_sub('PENDING', 'sub_x', {'status': 'ACTIVE', 'deleted': True})

        self.sync()

        self.assertStatuses((inactive, 'CANCELED'), (expired, 'EXPIRED'), (deleted, 'CANCELED'))

    def test_unknown_status_and_remote_due_date_change_nothing(self):
        subscription = self.make_sub('ACTIVE', 'sub_u', {'status': 'SOMETHING_NEW', 'nextDueDate': '2030-01-10'})

        with self.assertLogs(sync_asaas_subscriptions.logger, 'WARNING'):
            self.sync()

        self.assertStatuses((subscription, 'ACTIVE'))
        self.assertEqual(subscription.next_due_date, days(0))

    def test_api_error_skips_only_that_subscription(self):
        broken = self.make_sub('ACTIVE', 'sub_b')
        ok = self.make_sub('ACTIVE', 'sub_o', {'status': 'INACTIVE'})
        self.asaas.failures['GET', '/subscriptions/sub_b'] = (500, 'down')

        self.sync()

        self.assertStatuses((broken, 'ACTIVE'), (ok, 'CANCELED'))

    def test_missed_payment_webhook_is_recovered(self):
        subscription = self.make_sub('PENDING', 'sub_1')
        self.asaas.payments['pay_1'] = asaas_payment(status='CONFIRMED')

        self.sync()

        self.assertStatuses((subscription, 'ACTIVE'))
        self.assertEqual(Payment.objects.get().subscription, subscription)

    def test_upgrade_restores_payers_that_the_old_version_revoked(self):
        subscription = self.make_sub('PAST_DUE', 'sub_1')
        make_payment(subscription.user, status='RECEIVED')
        self.asaas.payments['pay_1'] = asaas_payment(status='RECEIVED')

        self.sync()
        call_command('revoke_expired_access', stdout=StringIO())

        self.assertStatuses((subscription, 'ACTIVE'))

    def test_upgrade_does_not_reactivate_who_stopped_paying(self):
        """Version 0.1.0 stored an overdue Pix charge as CANCELED."""
        subscription = self.make_sub('PAST_DUE', 'sub_1')
        subscription.cycle = 'YEARLY'
        subscription.save()
        make_payment(subscription.user, 'pay_1', status='RECEIVED', due_date=days(-300))
        make_payment(subscription.user, 'pay_2', status='CANCELED', due_date=days(-30))
        self.asaas.payments['pay_1'] = asaas_payment('pay_1', status='RECEIVED', due=days(-300))
        self.asaas.payments['pay_2'] = asaas_payment('pay_2', status='OVERDUE', due=days(-30))

        self.sync()

        self.assertStatuses((subscription, 'PAST_DUE'))
        self.assertEqual(Payment.objects.get(asaas_payment_id='pay_2').status, 'OVERDUE')

    def test_replays_pending_events_and_deletes_old_ones(self):
        subscription = self.make_sub('PENDING', 'sub_1')
        now = timezone.now()
        for event_id, payment_id in (('evt_new', 'pay_1'), ('evt_old', 'pay_2')):
            WebhookEvent.objects.create(
                event_id=event_id, event='PAYMENT_CONFIRMED', asaas_payment_id=payment_id,
                asaas_subscription_id='sub_1', payload=asaas_payment(payment_id), asaas_created_at=now,
            )
        WebhookEvent.objects.filter(event_id='evt_old').update(
            received_at=now - timedelta(days=91), processed_at=now,
        )

        self.sync()

        self.assertStatuses((subscription, 'ACTIVE'))
        event = WebhookEvent.objects.get()
        self.assertEqual(event.event_id, 'evt_new')
        self.assertIsNotNone(event.processed_at)
