"""Settings read by the app, all prefixed with ASAAS_ in the Django settings."""
from django.conf import settings

DEFAULTS = {
    'API_URL': 'https://api-sandbox.asaas.com/v3',
    'API_KEY': '',
    'WEBHOOK_TOKEN': '',
    'REQUEST_TIMEOUT': 10,
    'GRACE_PERIOD_DAYS': 3,
    'USER_AGENT': 'asaas-saas-subscription-integration',
}


def get(name):
    """Read on every call, so override_settings and late configuration work."""
    return getattr(settings, f'ASAAS_{name}', DEFAULTS[name])
