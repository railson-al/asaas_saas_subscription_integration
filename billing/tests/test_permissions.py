from django.contrib.auth.models import AnonymousUser
from django.test import RequestFactory, TestCase
from django.urls import reverse, reverse_lazy
from rest_framework.test import APIClient

from ..models import Plan
from ..permissions import HasActiveSubscription, check_feature_limit

from .helpers import make_plan, make_subscription, make_user


class FeatureLimitTests(TestCase):
    def test_plan_str(self):
        self.assertEqual(str(make_plan()), 'Pro Plan')

    def test_limit_is_checked_against_the_current_count(self):
        user = make_subscription(status='ACTIVE').user

        self.assertTrue(check_feature_limit(user, 'max_projects', 3))
        self.assertFalse(check_feature_limit(user, 'max_projects', 5))
        self.assertFalse(check_feature_limit(user, 'max_projects', 10))

    def test_unlimited_and_missing(self):
        user = make_subscription(status='ACTIVE', plan=make_plan(features={'max_projects': -1})).user

        self.assertTrue(check_feature_limit(user, 'max_projects', 1000))
        self.assertFalse(check_feature_limit(user, 'max_users', 0))

    def test_without_subscription(self):
        self.assertFalse(check_feature_limit(make_user(), 'max_projects', 0))
        self.assertFalse(check_feature_limit(AnonymousUser(), 'max_projects', 0))

    def test_requires_an_active_subscription(self):
        subscription = make_subscription()
        for status in ('PENDING', 'PAST_DUE', 'CANCELED', 'EXPIRED'):
            with self.subTest(status):
                subscription.status = status
                subscription.save()
                self.assertFalse(check_feature_limit(subscription.user, 'max_projects', 0))


class HasActiveSubscriptionTests(TestCase):
    def allowed(self, user):
        request = RequestFactory().get('/')
        request.user = user
        return HasActiveSubscription().has_permission(request, None)

    def test_only_active_subscribers_are_allowed(self):
        self.assertTrue(self.allowed(make_subscription(status='ACTIVE').user))
        self.assertFalse(self.allowed(make_subscription(user=make_user('late'), status='PAST_DUE').user))
        self.assertFalse(self.allowed(make_user('none')))
        self.assertFalse(self.allowed(AnonymousUser()))


class PlanPermissionTests(TestCase):
    url = reverse_lazy('plan-list')
    new_plan = {'name': 'Team', 'monthly_price': '99.00', 'yearly_price': '990.00', 'features': {}}

    def setUp(self):
        make_plan()

    def test_anyone_can_list_plans(self):
        response = APIClient().get(self.url)

        self.assertEqual(response.status_code, 200)

    def test_regular_user_cannot_create_plan(self):
        client = APIClient()
        client.force_authenticate(make_user())

        response = client.post(self.url, self.new_plan, format='json')

        self.assertEqual(response.status_code, 403)
        self.assertFalse(Plan.objects.filter(name='Team').exists())

    def staff_client(self):
        client = APIClient()
        client.force_authenticate(make_user('staff', is_staff=True))
        return client

    def test_plan_in_use_cannot_be_deleted(self):
        plan = make_subscription().plan

        response = self.staff_client().delete(reverse('plan-detail', args=[plan.pk]))

        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(response.data), ['error'])
        self.assertTrue(Plan.objects.filter(pk=plan.pk).exists())

    def test_unused_plan_can_be_deleted(self):
        url = reverse('plan-detail', args=[Plan.objects.get().pk])
        client = self.staff_client()

        self.assertEqual(client.delete(url).status_code, 204)

        response = client.delete(url)
        self.assertEqual((response.status_code, list(response.data)), (404, ['error']))

    def test_invalid_plan_uses_the_standard_error(self):
        response = self.staff_client().post(self.url, {**self.new_plan, 'monthly_price': 'x'}, format='json')

        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.data['fields']), ['monthly_price'])

    def test_staff_can_create_plan(self):
        client = APIClient()
        client.force_authenticate(make_user(is_staff=True))

        response = client.post(self.url, self.new_plan, format='json')

        self.assertEqual(response.status_code, 201)
        self.assertTrue(Plan.objects.filter(name='Team').exists())
