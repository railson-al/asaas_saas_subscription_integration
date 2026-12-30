from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase, override_settings

from ..models import Payment
from ..services import state
from ..services.payloads import InvalidPayload
from ..services.state import (
    Outcome, add_cycle, apply_payment, apply_remote_payment, close_subscription, update_payment_details,
)

from .helpers import asaas_payment, days, make_payment, make_subscription, make_user

STATUSES = Payment.Status.values

# Written out again instead of imported, so a change to the table has to be deliberate.
ALLOWED = {
    'PENDING': {'CONFIRMED', 'RECEIVED', 'OVERDUE', 'REFUNDED', 'CHARGEBACK', 'CANCELED'},
    'OVERDUE': {'CONFIRMED', 'RECEIVED', 'REFUNDED', 'CHARGEBACK', 'CANCELED'},
    'CONFIRMED': {'RECEIVED', 'REFUNDED', 'CHARGEBACK'},
    'RECEIVED': {'REFUNDED', 'CHARGEBACK'},
    'CHARGEBACK': {'REFUNDED'},
    'CANCELED': {'CONFIRMED', 'RECEIVED', 'REFUNDED'},
    'REFUNDED': set(),
}
ALLOWED_AUTHORITATIVE = {'CHARGEBACK': {'CONFIRMED', 'RECEIVED'}, 'CANCELED': {'PENDING', 'OVERDUE'}}


class TransitionTableTests(TestCase):
    def check_table(self, authoritative):
        payment = make_payment(make_user())
        for source in STATUSES:
            allowed = ALLOWED[source] | (ALLOWED_AUTHORITATIVE.get(source, set()) if authoritative else set())
            for target in STATUSES:
                with self.subTest(f'{source} -> {target}', authoritative=authoritative):
                    Payment.objects.update(status=source)
                    apply_payment(asaas_payment(subscription=None), target, authoritative=authoritative)
                    payment.refresh_from_db()
                    self.assertEqual(payment.status, target if target in allowed else source)

    def test_every_pair_from_events(self):
        self.check_table(authoritative=False)

    def test_every_pair_from_an_authoritative_source(self):
        self.check_table(authoritative=True)


class ApplyPaymentTests(TestCase):
    def setUp(self):
        self.subscription = make_subscription()
        self.user = self.subscription.user

    def apply(self, target, payment_id='pay_1', due=None, **kwargs):
        outcome = apply_payment(asaas_payment(payment_id, due=due), target, **kwargs)
        self.subscription.refresh_from_db()
        return outcome

    def test_creates_the_payment_linked_to_the_subscription(self):
        self.apply('PENDING')

        payment = Payment.objects.get(asaas_payment_id='pay_1')
        self.assertEqual(payment.user, self.user)
        self.assertEqual(payment.subscription, self.subscription)
        self.assertEqual(payment.value, Decimal('29.90'))
        self.assertEqual(payment.due_date, days(0))
        self.assertEqual(self.subscription.status, 'PENDING')

    def test_confirmed_activates_and_received_is_not_a_second_payment(self):
        self.assertIs(self.apply('CONFIRMED'), Outcome.BECAME_PAID)
        self.assertEqual(self.subscription.status, 'ACTIVE')
        self.assertIs(self.apply('RECEIVED'), Outcome.NONE)
        self.assertEqual(self.subscription.status, 'ACTIVE')

    def test_unmatched_payment_is_reported_and_not_stored(self):
        outcome = apply_payment(asaas_payment(subscription='sub_unknown'), 'CONFIRMED')

        self.assertIs(outcome, Outcome.UNMATCHED)
        self.assertFalse(Payment.objects.exists())

    def test_late_payment_created_does_not_reopen_a_paid_payment(self):
        self.apply('CONFIRMED')
        self.apply('PENDING')

        self.assertEqual(Payment.objects.get().status, 'CONFIRMED')
        self.assertEqual(self.subscription.status, 'ACTIVE')

    def test_overdue_does_not_change_the_subscription(self):
        self.apply('CONFIRMED', due=days(-31))
        self.apply('OVERDUE', 'pay_2', due=days(0))

        self.assertEqual(self.subscription.status, 'ACTIVE')
        self.assertEqual(self.subscription.next_due_date, days(0))

    def test_payment_of_an_old_period_does_not_activate(self):
        self.apply('RECEIVED', due=days(-60))

        self.assertEqual(self.subscription.status, 'PENDING')

    @override_settings(ASAAS_GRACE_PERIOD_DAYS=3)
    def test_activation_uses_the_grace_period(self):
        for offset, expected in ((-3, 'ACTIVE'), (-4, 'PENDING')):
            with self.subTest(offset):
                self.subscription.status = 'PENDING'
                self.subscription.save()
                Payment.objects.all().delete()
                make_payment(self.user, 'pay_next', subscription=self.subscription, due_date=days(offset))
                self.apply('CONFIRMED', due=days(offset - 31))
                self.assertEqual(self.subscription.next_due_date, days(offset))
                self.assertEqual(self.subscription.status, expected)

    def test_past_due_subscription_is_reactivated_by_a_payment(self):
        self.subscription.status = 'PAST_DUE'
        self.subscription.save()

        self.apply('CONFIRMED')

        self.assertEqual(self.subscription.status, 'ACTIVE')

    def test_closed_subscriptions_never_reactivate(self):
        for number, status in enumerate(('CANCELED', 'EXPIRED')):
            with self.subTest(status):
                close_subscription('sub_1', status)
                self.apply('CONFIRMED', f'pay_{number}')
                self.assertEqual(self.subscription.status, status)

    def test_refund_of_the_current_payment_revokes_access(self):
        self.apply('CONFIRMED', 'pay_old', due=days(-31))
        self.apply('CONFIRMED', 'pay_now', due=days(0))

        self.assertIs(self.apply('REFUNDED', 'pay_now', due=days(0)), Outcome.REVERSED)

        self.assertEqual(self.subscription.status, 'PAST_DUE')
        self.assertLessEqual(self.subscription.next_due_date, days(0))

    def test_reversed_renewal_revokes_access_even_with_the_next_charge_open(self):
        """Asaas creates the next charge about 40 days ahead, so it is usually there already."""
        for target in ('REFUNDED', 'CHARGEBACK'):
            with self.subTest(target):
                Payment.objects.all().delete()
                self.apply('CONFIRMED', 'pay_1', due=days(-31))
                self.apply('CONFIRMED', 'pay_2', due=days(0))
                self.apply('PENDING', 'pay_3', due=days(30))
                self.assertEqual(self.subscription.status, 'ACTIVE')

                self.apply(target, 'pay_2', due=days(0))

                self.assertEqual(self.subscription.status, 'PAST_DUE')
                self.assertEqual(self.subscription.next_due_date, days(0))

    def test_canceled_charge_is_not_the_next_one(self):
        self.apply('CONFIRMED', 'pay_1', due=days(0))
        self.apply('CANCELED', 'pay_2', due=days(10))
        self.apply('PENDING', 'pay_3', due=days(30))

        self.assertEqual(self.subscription.next_due_date, days(30))

    def test_refund_of_the_only_payment_revokes_access(self):
        self.apply('CONFIRMED')
        self.apply('REFUNDED')

        self.assertEqual(self.subscription.status, 'PAST_DUE')

    def test_refund_of_an_older_payment_keeps_access(self):
        self.apply('CONFIRMED', 'pay_old', due=days(-31))
        self.apply('CONFIRMED', 'pay_now', due=days(0))
        paid_through = self.subscription.next_due_date

        self.apply('REFUNDED', 'pay_old', due=days(-31))

        self.assertEqual(self.subscription.status, 'ACTIVE')
        self.assertEqual(self.subscription.next_due_date, paid_through)

    def test_next_due_date_comes_from_the_next_open_charge(self):
        self.apply('CONFIRMED')
        self.assertEqual(self.subscription.next_due_date, add_cycle(days(0), 'MONTHLY'))

        self.apply('PENDING', 'pay_2', due=days(29))
        self.assertEqual(self.subscription.next_due_date, days(29))

    def test_next_due_date_is_unchanged_while_nothing_is_paid(self):
        self.apply('PENDING', due=days(20))

        self.assertEqual(self.subscription.next_due_date, days(0))

    def test_payment_recorded_before_the_link_existed_is_linked_and_counts(self):
        """Rows from version 0.1.0: paid, but the payer was moved to PAST_DUE."""
        make_payment(self.user, status='RECEIVED')
        self.subscription.status = 'PAST_DUE'
        self.subscription.save()

        self.assertIs(self.apply('RECEIVED'), Outcome.BECAME_PAID)

        self.assertEqual(Payment.objects.get().subscription, self.subscription)
        self.assertEqual(self.subscription.status, 'ACTIVE')

    def test_details_change_only_while_the_payment_is_open(self):
        for status in STATUSES:
            with self.subTest(status):
                Payment.objects.all().delete()
                payment = make_payment(self.user, status=status, subscription=self.subscription)
                update_payment_details(asaas_payment(value=50, due=days(9)))
                payment.refresh_from_db()
                changed = status in ('PENDING', 'OVERDUE')
                self.assertEqual(payment.value, Decimal('50.00') if changed else Decimal('29.90'))
                self.assertEqual(payment.due_date, days(9) if changed else days(0))

    def test_invalid_payload(self):
        for bad in ({'value': 'abc'}, {'value': 1e12}, {'dueDate': '31/12/2026'}, {'dueDate': None}, {'id': None}):
            with self.subTest(bad), self.assertRaises(InvalidPayload):
                apply_payment(asaas_payment(**bad), 'PENDING')


class RemotePaymentTests(TestCase):
    def setUp(self):
        self.subscription = make_subscription()

    def status_after(self, local, **remote):
        Payment.objects.all().delete()
        payment = make_payment(self.subscription.user, status=local, subscription=self.subscription)
        apply_remote_payment(asaas_payment(**remote))
        payment.refresh_from_db()
        return payment.status

    def test_pending_never_moves_an_existing_payment(self):
        for local in STATUSES:
            with self.subTest(local):
                self.assertEqual(self.status_after(local, status='PENDING'), local)

    def test_status_mapping(self):
        for local, remote, expected in (
            ('PENDING', 'CONFIRMED', 'CONFIRMED'),
            ('PENDING', 'RECEIVED_IN_CASH', 'RECEIVED'),
            ('OVERDUE', 'DUNNING_RECEIVED', 'RECEIVED'),
            ('CHARGEBACK', 'CONFIRMED', 'CONFIRMED'),
            ('CHARGEBACK', 'RECEIVED', 'RECEIVED'),
            ('CONFIRMED', 'REFUND_REQUESTED', 'CONFIRMED'),
        ):
            with self.subTest(f'{local} / {remote}'):
                self.assertEqual(self.status_after(local, status=remote), expected)

    def test_deleted_payment_is_canceled(self):
        self.assertEqual(self.status_after('PENDING', status='PENDING', deleted=True), 'CANCELED')

    def test_unusable_payment_is_logged(self):
        with self.assertLogs(state.logger, 'ERROR'):
            self.assertIs(apply_remote_payment(asaas_payment(dueDate='x')), Outcome.NONE)


class CycleTests(TestCase):
    def test_month_end_is_clamped(self):
        for start, cycle, expected in (
            (date(2027, 1, 31), 'MONTHLY', date(2027, 2, 28)),
            (date(2028, 1, 31), 'MONTHLY', date(2028, 2, 29)),
            (date(2027, 12, 31), 'MONTHLY', date(2028, 1, 31)),
            (date(2028, 2, 29), 'YEARLY', date(2029, 2, 28)),
            (date(2028, 2, 29), 'MONTHLY', date(2028, 3, 29)),
            (date(2027, 5, 10), 'YEARLY', date(2028, 5, 10)),
        ):
            with self.subTest(f'{start} {cycle}'):
                self.assertEqual(add_cycle(start, cycle), expected)

    @patch.object(state.timezone, 'localdate', return_value=date(2027, 1, 31))
    def test_payment_on_31_january_is_paid_through_28_february(self, _):
        subscription = make_subscription()

        apply_payment(asaas_payment(due=date(2027, 1, 31)), 'CONFIRMED')

        subscription.refresh_from_db()
        self.assertEqual(subscription.next_due_date, date(2027, 2, 28))
        self.assertEqual(subscription.status, 'ACTIVE')
