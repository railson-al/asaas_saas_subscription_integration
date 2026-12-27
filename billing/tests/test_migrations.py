from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase

from .helpers import days, make_user


class MigrationFrom0001Tests(TransactionTestCase):
    def migrate(self, name):
        executor = MigrationExecutor(connection)
        executor.migrate([('billing', name)])
        return executor.loader.project_state([('billing', name)]).apps

    def tearDown(self):
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

    def test_existing_rows_survive(self):
        user = make_user()
        old = self.migrate('0001_initial')
        plan = old.get_model('billing', 'Plan').objects.create(name='Pro', monthly_price=10, yearly_price=100)
        subscription = old.get_model('billing', 'Subscription').objects.create(
            user_id=user.pk, plan=plan, asaas_subscription_id='sub_1', status='ACTIVE', billing_type='PIX',
            cycle='MONTHLY', next_due_date=days(3),
        )
        payment = old.get_model('billing', 'Payment').objects.create(
            user_id=user.pk, asaas_payment_id='pay_1', value=10, billing_type='PIX', status='RECEIVED',
            due_date=days(0),
        )

        new = self.migrate('0002_billing_reliability')

        migrated = new.get_model('billing', 'Subscription').objects.get(pk=subscription.pk)
        self.assertEqual((migrated.status, migrated.next_due_date), ('ACTIVE', days(3)))
        migrated = new.get_model('billing', 'Payment').objects.get(pk=payment.pk)
        self.assertEqual((migrated.status, migrated.subscription), ('RECEIVED', None))
        self.assertFalse(new.get_model('billing', 'Customer').objects.exists())
