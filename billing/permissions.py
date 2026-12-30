from rest_framework import permissions

from .models import Subscription


def _active_subscription(user):
    # getattr covers anonymous users and users that never subscribed.
    subscription = getattr(user, 'subscription', None)
    if subscription and subscription.status == Subscription.Status.ACTIVE:
        return subscription
    return None


class HasActiveSubscription(permissions.BasePermission):
    """
    Allows access only to users with an ACTIVE subscription.
    """
    message = "You must have an active subscription to perform this action."

    def has_permission(self, request, view):
        return _active_subscription(request.user) is not None


class IsAdminOrReadOnly(permissions.BasePermission):
    """
    Anyone can read; only staff users can create, change or delete.
    """

    def has_permission(self, request, view):
        if request.method in permissions.SAFE_METHODS:
            return True
        return bool(request.user and request.user.is_staff)


def check_feature_limit(user, feature_key, current_count):
    """
    True if the user's active plan allows one more item of `feature_key`.
    A limit of -1 means unlimited; a missing feature means zero.
    """
    subscription = _active_subscription(user)
    if subscription is None:
        return False
    limit = (subscription.plan.features or {}).get(feature_key, 0)
    return limit == -1 or current_count < limit
