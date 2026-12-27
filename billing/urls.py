from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import PaymentView, PendingPixView, PlanViewSet, SubscribeView, SubscriptionStatusView, WebhookView

router = DefaultRouter()
router.register(r'plans', PlanViewSet, basename='plan')

urlpatterns = [
    path('', include(router.urls)),
    path('me/', SubscriptionStatusView.as_view(), name='subscription_status'),
    path('subscribe/', SubscribeView.as_view(), name='subscribe'),
    path('pay/', PaymentView.as_view(), name='pay'),
    path('pix/pending/', PendingPixView.as_view(), name='pending_pix'),
    path('webhooks/asaas/', WebhookView.as_view(), name='webhook_asaas'),
]
