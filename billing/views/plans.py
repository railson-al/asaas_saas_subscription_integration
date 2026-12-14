from rest_framework import viewsets
from billing.models import Plan
from billing.permissions import IsAdminOrReadOnly
from billing.serializers import PlanSerializer

class PlanViewSet(viewsets.ModelViewSet):
    """
    A viewset for viewing and editing plan instances.
    Provides `list`, `create`, `retrieve`, `update` and `destroy` actions.
    """
    serializer_class = PlanSerializer
    queryset = Plan.objects.all().order_by('monthly_price')
    # Anyone can list plans (signup page); only staff can create, change or delete them.
    permission_classes = [IsAdminOrReadOnly]

