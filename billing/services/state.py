"""
The only place where payment and subscription state changes.

Webhooks, API polling and the views all call apply_payment. A transition that is
not in the table is ignored, so duplicated and late events are harmless.
Locks are always taken in the same order: Subscription, then Payment.
"""
import calendar
import enum
import logging
import uuid
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from .. import conf
from ..models import Cycle, Payment, Subscription
from .payloads import InvalidPayload, parse_payment

logger = logging.getLogger(__name__)

P = Payment.Status
S = Subscription.Status

TRANSITIONS = {
    P.PENDING: {P.CONFIRMED, P.RECEIVED, P.OVERDUE, P.REFUNDED, P.CHARGEBACK, P.CANCELED},
    P.OVERDUE: {P.CONFIRMED, P.RECEIVED, P.REFUNDED, P.CHARGEBACK, P.CANCELED},
    P.CONFIRMED: {P.RECEIVED, P.REFUNDED, P.CHARGEBACK},
    P.RECEIVED: {P.REFUNDED, P.CHARGEBACK},
    P.CHARGEBACK: {P.REFUNDED},
    P.CANCELED: {P.CONFIRMED, P.RECEIVED, P.REFUNDED},
    P.REFUNDED: set(),
}

# Steps back that a late event could trigger by mistake. They need a source that
# means exactly this: a dedicated event, or the current status read from the API.
AUTHORITATIVE_TRANSITIONS = {
    P.CHARGEBACK: {P.CONFIRMED, P.RECEIVED},
    P.CANCELED: {P.PENDING, P.OVERDUE},
}

REMOTE_PAYMENT_STATUS = {
    'PENDING': P.PENDING,
    'AWAITING_RISK_ANALYSIS': P.PENDING,
    'CONFIRMED': P.CONFIRMED,
    'RECEIVED': P.RECEIVED,
    'RECEIVED_IN_CASH': P.RECEIVED,
    'DUNNING_RECEIVED': P.RECEIVED,
    'OVERDUE': P.OVERDUE,
    'DUNNING_REQUESTED': P.OVERDUE,
    'REFUNDED': P.REFUNDED,
    'CHARGEBACK_REQUESTED': P.CHARGEBACK,
    'CHARGEBACK_DISPUTE': P.CHARGEBACK,
    'AWAITING_CHARGEBACK_REVERSAL': P.CONFIRMED,
}


class Outcome(enum.Enum):
    BECAME_PAID = 'became_paid'
    REVERSED = 'reversed'
    NONE = 'none'
    UNMATCHED = 'unmatched'  # no local row to apply it to


@transaction.atomic
def apply_payment(data, target, *, authoritative=False, user=None, local_id=None):
    """
    Create the local payment for an Asaas payment object, or move it to `target`,
    and update its subscription.

    `user` and `local_id` are the owner and the primary key of a one-off payment
    that has no local row yet. For subscription payments the owner comes from the
    subscription.
    """
    fields = parse_payment(data)
    subscription = _lock_subscription(fields['subscription'])
    owner_id = subscription.user_id if subscription else getattr(user, 'pk', None)

    created = False
    if owner_id is not None:
        _, created = Payment.objects.get_or_create(
            asaas_payment_id=fields['id'],
            defaults={
                'id': local_id or uuid.uuid4(),
                'user_id': owner_id,
                'subscription': subscription,
                'value': fields['value'],
                'billing_type': fields['billingType'],
                'status': target,
                'due_date': fields['dueDate'],
            },
        )
    payment = _lock_payment(fields['id'])
    if payment is None:
        return Outcome.UNMATCHED

    was_paid = not created and payment.status in Payment.PAID_STATUSES
    newly_linked = subscription is not None and payment.subscription_id != subscription.pk
    if not created:
        _move(payment, target, authoritative)
        if newly_linked:
            payment.subscription = subscription
        payment.save(update_fields=['status', 'subscription', 'updated_at'])
    is_paid = payment.status in Payment.PAID_STATUSES

    outcome = Outcome.NONE
    # A payment recorded before it was linked never reached the subscription, so
    # linking it counts as paying it.
    if is_paid and (not was_paid or newly_linked):
        outcome = Outcome.BECAME_PAID
    elif was_paid and not is_paid:
        outcome = Outcome.REVERSED

    if subscription:
        _update_subscription(subscription, outcome)
    return outcome


def apply_remote_payment(remote):
    """Apply a payment object just read from the Asaas API."""
    target = P.CANCELED if remote.get('deleted') else REMOTE_PAYMENT_STATUS.get(remote.get('status'))
    if target is None:
        logger.info('Payment %s has Asaas status %r; left unchanged', remote.get('id'), remote.get('status'))
        return Outcome.NONE
    try:
        # A polled PENDING may be older than a webhook we already applied, so it
        # can create a row but never move an existing one.
        return apply_payment(remote, target, authoritative=target != P.PENDING)
    except InvalidPayload as exc:
        logger.error('Asaas returned an unusable payment: %s', exc)
        return Outcome.NONE


@transaction.atomic
def update_payment_details(data):
    """Copy a new value or due date while the payment can still be paid."""
    fields = parse_payment(data)
    subscription = _lock_subscription(fields['subscription'])
    payment = _lock_payment(fields['id'])
    if payment is None:
        return Outcome.UNMATCHED
    if payment.status in Payment.OPEN_STATUSES:
        payment.value = fields['value']
        payment.due_date = fields['dueDate']
        payment.save(update_fields=['value', 'due_date', 'updated_at'])
        if subscription:
            _update_subscription(subscription, Outcome.NONE)
    return Outcome.NONE


@transaction.atomic
def close_subscription(asaas_subscription_id, status):
    """Mark a subscription CANCELED or EXPIRED. Nothing reopens it afterwards."""
    subscription = _lock_subscription(asaas_subscription_id)
    if subscription is None:
        return Outcome.UNMATCHED
    subscription.status = status
    subscription.save(update_fields=['status', 'updated_at'])
    return Outcome.NONE


def add_cycle(day, cycle):
    """One month or one year later, clamped to the end of the month (31 Jan -> 28 Feb)."""
    months = day.month - 1 + (12 if cycle == Cycle.YEARLY else 1)
    year, month = day.year + months // 12, months % 12 + 1
    return day.replace(year=year, month=month, day=min(day.day, calendar.monthrange(year, month)[1]))


def _lock_subscription(asaas_subscription_id):
    if not asaas_subscription_id:
        return None
    return Subscription.objects.select_for_update().filter(asaas_subscription_id=asaas_subscription_id).first()


def _lock_payment(asaas_payment_id):
    return Payment.objects.select_for_update().filter(asaas_payment_id=asaas_payment_id).first()


def _move(payment, target, authoritative):
    if payment.status == target:
        return
    allowed = TRANSITIONS[payment.status]
    if authoritative:
        allowed = allowed | AUTHORITATIVE_TRANSITIONS.get(payment.status, set())
    if target in allowed:
        payment.status = target
    else:
        logger.info('Payment %s: ignored %s -> %s', payment.asaas_payment_id, payment.status, target)


def _paid_through(subscription):
    """The date the next charge is due after the latest paid one, or None if nothing is paid."""
    payments = subscription.payments
    latest_paid = payments.filter(status__in=Payment.PAID_STATUSES).order_by('-due_date').first()
    if latest_paid is None:
        return None
    # A refunded or charged back charge still marks where the paid period ends.
    next_charge = (
        payments.filter(due_date__gt=latest_paid.due_date)
        .exclude(status=P.CANCELED)
        .order_by('due_date')
        .first()
    )
    return next_charge.due_date if next_charge else add_cycle(latest_paid.due_date, subscription.cycle)


def _update_subscription(subscription, outcome):
    paid_through = _paid_through(subscription)
    if paid_through:
        subscription.next_due_date = paid_through

    today = timezone.localdate()
    if outcome is Outcome.BECAME_PAID and subscription.status in (S.PENDING, S.PAST_DUE):
        grace = timedelta(days=conf.get('GRACE_PERIOD_DAYS'))
        if paid_through + grace >= today:
            subscription.status = S.ACTIVE
    elif outcome is Outcome.REVERSED and subscription.status == S.ACTIVE:
        if paid_through is None or paid_through <= today:
            subscription.status = S.PAST_DUE
    subscription.save(update_fields=['status', 'next_due_date', 'updated_at'])
