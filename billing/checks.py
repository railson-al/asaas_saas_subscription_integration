from django.core.checks import Warning, register

from . import conf

MIN_WEBHOOK_TOKEN_LENGTH = 32
OLD_SANDBOX_HOST = '//sandbox.asaas.com'


@register()
def check_asaas_settings(app_configs, **kwargs):
    # Warnings, not errors: migrations and builds must run without credentials.
    warnings = []
    if not conf.get('API_KEY'):
        warnings.append(Warning(
            'ASAAS_API_KEY is empty.',
            hint='Calls to Asaas will be rejected until it is set.',
            id='billing.W001',
        ))
    if len(conf.get('WEBHOOK_TOKEN') or '') < MIN_WEBHOOK_TOKEN_LENGTH:
        warnings.append(Warning(
            f'ASAAS_WEBHOOK_TOKEN is empty or shorter than {MIN_WEBHOOK_TOKEN_LENGTH} characters.',
            hint='Use a long random value. With an empty token every webhook is rejected.',
            id='billing.W002',
        ))
    if OLD_SANDBOX_HOST in conf.get('API_URL'):
        warnings.append(Warning(
            'ASAAS_API_URL points to the old sandbox host.',
            hint=f"Use {conf.DEFAULTS['API_URL']}.",
            id='billing.W003',
        ))
    return warnings
