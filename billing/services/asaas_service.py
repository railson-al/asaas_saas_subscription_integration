import requests
from django.conf import settings
from rest_framework.exceptions import APIException


class AsaasAPIException(APIException):
    status_code = 503
    default_detail = 'Service temporarily unavailable, try again later.'
    default_code = 'service_unavailable'


def get_asaas_headers():
    return {
        'access_token': settings.ASAAS_API_KEY,
        'Content-Type': 'application/json'
    }


def _request(method, path, error_message, ok_statuses=(200,), **kwargs):
    """Call the Asaas API with a timeout and turn any failure into AsaasAPIException."""
    url = f"{settings.ASAAS_API_URL}{path}"
    try:
        response = requests.request(
            method,
            url,
            headers=get_asaas_headers(),
            timeout=settings.ASAAS_REQUEST_TIMEOUT,
            **kwargs,
        )
    except requests.RequestException as exc:
        raise AsaasAPIException(detail=f"{error_message}: {exc}") from exc

    if response.status_code in ok_statuses:
        return response.json()
    raise AsaasAPIException(detail=f"{error_message}: {response.text}")


def create_customer(user, cpf_cnpj=None):
    payload = {
        "name": user.get_full_name() or user.username,
        "email": user.email,
    }
    if cpf_cnpj:
        payload["cpfCnpj"] = cpf_cnpj

    data = _request('POST', '/customers', 'Error creating Asaas customer', ok_statuses=(200, 201), json=payload)
    return data.get('id')


def create_payment(customer_id, billing_type, value, due_date, description=""):
    payload = {
        "customer": customer_id,
        "billingType": billing_type,
        "value": float(value),
        "dueDate": due_date.strftime("%Y-%m-%d"),
        "description": description
    }
    return _request('POST', '/payments', 'Error creating Asaas payment', ok_statuses=(200, 201), json=payload)


def get_pix_qrcode(payment_id):
    return _request('GET', f'/payments/{payment_id}/pixQrCode', 'Error getting Pix QR Code')


def create_subscription(customer_id, billing_type, value, cycle, next_due_date, description=""):
    payload = {
        "customer": customer_id,
        "billingType": billing_type,
        "value": float(value),
        "nextDueDate": next_due_date.strftime("%Y-%m-%d"),
        "cycle": cycle,
        "description": description
    }
    return _request('POST', '/subscriptions', 'Error creating Asaas subscription', ok_statuses=(200, 201), json=payload)


def update_subscription(subscription_id, value, cycle, next_due_date):
    payload = {
        "value": float(value),
        "cycle": cycle,
        "nextDueDate": next_due_date.strftime("%Y-%m-%d"),
    }
    # Asaas updates a subscription with POST /v3/subscriptions/{id}
    return _request(
        'POST', f'/subscriptions/{subscription_id}', 'Error updating Asaas subscription',
        ok_statuses=(200, 201), json=payload,
    )


def cancel_subscription(subscription_id):
    return _request(
        'DELETE', f'/subscriptions/{subscription_id}', 'Error canceling Asaas subscription',
        ok_statuses=(200, 201),
    )


def get_subscription(subscription_id):
    return _request('GET', f'/subscriptions/{subscription_id}', 'Error getting Asaas subscription')


def get_payment(payment_id):
    return _request('GET', f'/payments/{payment_id}', 'Error getting Asaas payment')


def get_subscription_payments(subscription_id):
    return _request('GET', f'/subscriptions/{subscription_id}/payments', 'Error getting Asaas subscription payments')
