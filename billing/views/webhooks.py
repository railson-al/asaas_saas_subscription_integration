import hmac
import logging

from django.db import transaction
from django.utils.decorators import method_decorator
from rest_framework import status
from rest_framework.exceptions import ParseError, UnsupportedMediaType
from rest_framework.parsers import JSONParser
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from .. import conf
from ..services.events import parse_event, receive_event
from ..services.payloads import InvalidPayload

logger = logging.getLogger(__name__)


# With ATOMIC_REQUESTS a processing error would also roll back the stored event.
@method_decorator(transaction.non_atomic_requests, name='dispatch')
class WebhookView(APIView):
    """
    Asaas repeats a delivery until it gets a 200 and pauses the queue after
    repeated failures. So a message that can never work is logged and answered
    with 200, and an unexpected error is left to become a 500.
    """
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = []
    parser_classes = [JSONParser]

    def post(self, request):
        if not self.has_valid_token(request):
            return Response({"error": "Unauthorized"}, status=status.HTTP_401_UNAUTHORIZED)

        try:
            event = parse_event(request.data)
        except (ParseError, UnsupportedMediaType, InvalidPayload) as exc:
            logger.error('Discarded Asaas webhook: %s', exc)
            event = None
        if event is not None:
            receive_event(event)
        return Response({"status": "received"}, status=status.HTTP_200_OK)

    def has_valid_token(self, request):
        # Bytes, because compare_digest raises TypeError on non-ASCII strings.
        received = request.headers.get('asaas-access-token', '').encode()
        expected = (conf.get('WEBHOOK_TOKEN') or '').encode()
        return bool(expected) and hmac.compare_digest(received, expected)
