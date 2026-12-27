from django.db.models import RestrictedError
from rest_framework import viewsets

from ..models import Plan
from ..permissions import IsAdminOrReadOnly
from ..serializers import PlanSerializer
from .base import Conflict, ErrorFormatMixin


class PlanViewSet(ErrorFormatMixin, viewsets.ModelViewSet):
    """
    A viewset for viewing and editing plan instances.
    Provides `list`, `create`, `retrieve`, `update` and `destroy` actions.
    """
    serializer_class = PlanSerializer
    queryset = Plan.objects.all().order_by('monthly_price')
    # Anyone can list plans (signup page); only staff can create, change or delete them.
    permission_classes = [IsAdminOrReadOnly]

    def perform_destroy(self, instance):
        try:
            super().perform_destroy(instance)
        except RestrictedError as exc:
            raise Conflict('This plan has subscriptions and cannot be deleted.') from exc
