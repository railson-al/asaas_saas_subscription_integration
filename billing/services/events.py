"""
Webhook events: store first, then process.

An event can arrive before the row it refers to is committed. It is kept
unprocessed and applied later by replay_events, called by the views right after
they save the row and by the sync_asaas_subscriptions command.
"""
import logging
import uuid
from datetime import datetime
from zoneinfo import ZoneInfo

from django.db import transaction
from django.utils import timezone

from ..models import Payment, Subscription, WebhookEvent
from . import state
from .payloads import AsaasPaymentSerializer, InvalidPayload, parse_payment

logger = logging.getLogger(__name__)

P = Payment.Status

PAYMENT_EVENTS = {
    'PAYMENT_CREATED': P.PENDING,
    'PAYMENT_CONFIRMED': P.CONFIRMED,
    'PAYMENT_RECEIVED': P.RECEIVED,
    'PAYMENT_OVERDUE': P.OVERDUE,
    'PAYMENT_REFUNDED': P.REFUNDED,
    'PAYMENT_DELETED': P.CANCELED,
    'PAYMENT_CHARGEBACK_REQUESTED': P.CHARGEBACK,
    'PAYMENT_CHARGEBACK_DISPUTE': P.CHARGEBACK,
}
# These two undo a chargeback and a deletion (see state.AUTHORITATIVE_TRANSITIONS).
REVERSAL_EVENTS = {
    'PAYMENT_AWAITING_CHARGEBACK_REVERSAL': P.CONFIRMED,
    'PAYMENT_RESTORED': P.PENDING,
}
PAYMENT_UPDATED = 'PAYMENT_UPDATED'
SUBSCRIPTION_END_EVENTS = {'SUBSCRIPTION_DELETED', 'SUBSCRIPTION_INACTIVATED'}

MAX_ID_LENGTH = 255
ASAAS_TIME_ZONE = ZoneInfo('America/Sao_Paulo')


def parse_event(body):
    """Build an unsaved WebhookEvent, or return None for a type we do not handle."""
    if not isinstance(body, dict) or not isinstance(body.get('event'), str):
        raise InvalidPayload('the body has no event name')

    name = body['event']
    event = WebhookEvent(
        event_id=_read_id(body['id']) if body.get('id') else str(uuid.uuid4()),
        event=name,
        asaas_created_at=_read_created_at(body.get('dateCreated')),
    )
    if name in PAYMENT_EVENTS or name in REVERSAL_EVENTS or name == PAYMENT_UPDATED:
        payment = body.get('payment')
        fields = parse_payment(payment)
        event.asaas_payment_id = fields['id']
        event.asaas_subscription_id = fields['subscription'] or ''
        event.payload = {key: payment.get(key) for key in AsaasPaymentSerializer().fields}
    elif name in SUBSCRIPTION_END_EVENTS:
        subscription = body.get('subscription')
        if not isinstance(subscription, dict):
            raise InvalidPayload('the event has no subscription')
        event.asaas_subscription_id = _read_id(subscription.get('id'))
    else:
        return None
    return event


def receive_event(event):
    """
    Store the event, then process it in a second transaction, so a failure while
    processing does not lose it. A repeated delivery finds the stored one.
    """
    stored, _ = WebhookEvent.objects.get_or_create(event_id=event.event_id, defaults={
        'event': event.event,
        'asaas_payment_id': event.asaas_payment_id,
        'asaas_subscription_id': event.asaas_subscription_id,
        'payload': event.payload,
        'asaas_created_at': event.asaas_created_at,
    })
    process_event(stored.pk)


@transaction.atomic
def process_event(event_pk):
    event = WebhookEvent.objects.select_for_update().filter(pk=event_pk, processed_at=None).first()
    if event is None:
        return
    if _apply(event) is state.Outcome.UNMATCHED:
        logger.info('%s has no local row yet; kept for replay', event)
        return
    event.processed_at = timezone.now()
    event.save(update_fields=['processed_at'])


def replay_events(payment_id=None, subscription_id=None):
    """Process stored events again, oldest first. One failure does not stop the others."""
    events = WebhookEvent.objects.filter(processed_at=None)
    if payment_id:
        events = events.filter(asaas_payment_id=payment_id)
    if subscription_id:
        events = events.filter(asaas_subscription_id=subscription_id)
    for pk in list(events.order_by('asaas_created_at', 'received_at').values_list('pk', flat=True)):
        try:
            process_event(pk)
        except Exception:
            logger.exception('Failed to replay webhook event %s', pk)


def _apply(event):
    if event.event in PAYMENT_EVENTS:
        return state.apply_payment(event.payload, PAYMENT_EVENTS[event.event])
    if event.event in REVERSAL_EVENTS:
        return state.apply_payment(event.payload, REVERSAL_EVENTS[event.event], authoritative=True)
    if event.event == PAYMENT_UPDATED:
        return state.update_payment_details(event.payload)
    return state.close_subscription(event.asaas_subscription_id, Subscription.Status.CANCELED)


def _read_id(value):
    if not isinstance(value, str) or not value or len(value) > MAX_ID_LENGTH or '\x00' in value:
        raise InvalidPayload('missing or invalid id')
    return value


def _read_created_at(value):
    """Asaas sends 'YYYY-MM-DD HH:MM:SS' in Brasilia time. It is only used to order events."""
    try:
        return datetime.strptime(value, '%Y-%m-%d %H:%M:%S').replace(tzinfo=ASAAS_TIME_ZONE)
    except (TypeError, ValueError):
        return timezone.now()
