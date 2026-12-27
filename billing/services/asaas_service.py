"""HTTP client for the Asaas API. Every failure is raised as AsaasAPIException."""
import logging

import requests
from rest_framework.exceptions import APIException

from .. import conf
from ..models import Customer

logger = logging.getLogger(__name__)

PAGE_SIZE = 100


class AsaasAPIException(APIException):
    """
    A failed call to Asaas. The real reason goes to the server log; the message
    here is generic because it reaches the API client.
    """
    status_code = 503
    default_detail = 'Payment provider unavailable, try again later.'
    default_code = 'asaas_unavailable'

    def __init__(self, asaas_status=None):
        self.asaas_status = asaas_status
        if asaas_status == 400:
            self.status_code = 400
            super().__init__('The payment provider rejected the request. Check the submitted data.', 'asaas_rejected')
        else:
            super().__init__()


def _headers():
    return {
        'access_token': conf.get('API_KEY'),
        'Content-Type': 'application/json',
        'User-Agent': conf.get('USER_AGENT'),
    }


def _request(method, path, **kwargs):
    url = f"{conf.get('API_URL').rstrip('/')}{path}"
    try:
        response = requests.request(
            method, url, headers=_headers(), timeout=conf.get('REQUEST_TIMEOUT'), **kwargs,
        )
    except requests.RequestException as exc:
        logger.error('Asaas %s %s failed: %s', method, path, exc)
        raise AsaasAPIException() from exc

    if response.status_code not in (200, 201):
        logger.error('Asaas %s %s returned %s: %s', method, path, response.status_code, response.text)
        raise AsaasAPIException(asaas_status=response.status_code)

    try:
        data = response.json()
    except ValueError as exc:
        logger.error('Asaas %s %s returned a body that is not JSON', method, path)
        raise AsaasAPIException() from exc
    if not isinstance(data, dict):
        logger.error('Asaas %s %s returned unexpected JSON', method, path)
        raise AsaasAPIException()
    return data


def _create(path, payload):
    data = _request('POST', path, json=payload)
    if not data.get('id'):
        logger.error('Asaas POST %s returned no id', path)
        raise AsaasAPIException()
    return data


def _create_once(path, payload, external_reference):
    """
    Create an object identified by our own id. After a timeout or a 5xx, Asaas
    may have created it anyway, so look for it once before giving up: a retry by
    the customer would create a second charge.
    """
    reference = str(external_reference)
    try:
        return _create(path, {**payload, 'externalReference': reference})
    except AsaasAPIException as error:
        if error.asaas_status and error.asaas_status < 500:
            raise  # rejected, so nothing was created
        try:
            found = _request('GET', path, params={'externalReference': reference}).get('data') or []
        except AsaasAPIException:
            found = []
        for item in found:
            if item.get('externalReference') == reference:
                return item
        logger.error('Asaas POST %s may have created an object with externalReference %s', path, reference)
        raise error


def _customer_payload(user, cpf_cnpj):
    # Works with custom user models: only the AbstractBaseUser API is assumed.
    full_name = user.get_full_name() if hasattr(user, 'get_full_name') else ''
    payload = {'name': full_name or str(user.get_username()), 'cpfCnpj': cpf_cnpj}
    email = getattr(user, user.get_email_field_name(), '')
    if email:
        payload['email'] = email
    return payload


def ensure_customer(user, cpf_cnpj):
    """Return the Asaas customer id of this user, creating the customer only once."""
    payload = _customer_payload(user, cpf_cnpj)
    customer = Customer.objects.filter(user=user).first()
    if customer:
        try:
            _request('PUT', f'/customers/{customer.asaas_customer_id}', json=payload)
            return customer.asaas_customer_id
        except AsaasAPIException as exc:
            if exc.asaas_status != 404:
                raise
            # Removed in Asaas, or the API key now belongs to another account: create again.

    customer_id = _create('/customers', payload)['id']
    Customer.objects.update_or_create(user=user, defaults={'asaas_customer_id': customer_id})
    return customer_id


def create_payment(customer_id, billing_type, value, due_date, external_reference, description=''):
    return _create_once('/payments', {
        'customer': customer_id,
        'billingType': billing_type,
        'value': float(value),
        'dueDate': due_date.isoformat(),
        'description': description,
    }, external_reference)


def get_payment(payment_id):
    return _request('GET', f'/payments/{payment_id}')


def get_pix_qrcode(payment_id):
    return _request('GET', f'/payments/{payment_id}/pixQrCode')


def create_subscription(customer_id, billing_type, value, cycle, next_due_date, external_reference, description=''):
    return _create_once('/subscriptions', {
        'customer': customer_id,
        'billingType': billing_type,
        'value': float(value),
        'nextDueDate': next_due_date.isoformat(),
        'cycle': cycle,
        'description': description,
    }, external_reference)


def update_subscription(subscription_id, value, cycle, next_due_date):
    return _request('PUT', f'/subscriptions/{subscription_id}', json={
        'value': float(value),
        'cycle': cycle,
        'nextDueDate': next_due_date.isoformat(),
    })


def cancel_subscription(subscription_id):
    return _request('DELETE', f'/subscriptions/{subscription_id}')


def get_subscription(subscription_id):
    return _request('GET', f'/subscriptions/{subscription_id}')


def get_subscription_payments(subscription_id):
    """All payments of a subscription, following the pagination."""
    payments = []
    while True:
        page = _request(
            'GET', f'/subscriptions/{subscription_id}/payments',
            params={'offset': len(payments), 'limit': PAGE_SIZE},
        )
        items = page.get('data') or []
        payments.extend(items)
        if not items or not page.get('hasMore'):
            return payments
