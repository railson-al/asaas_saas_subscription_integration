# billing

Reusable Django app for subscriptions and one-off payments with Asaas. If you copied this folder into your project, you need `django>=5.2`, `djangorestframework` and `requests`, then:

1. Add `'rest_framework'` and `'billing'` to `INSTALLED_APPS`.
2. Include `billing.urls` in your URLs, for example under `api/billing/`.
3. Set `ASAAS_API_KEY`, `ASAAS_WEBHOOK_TOKEN` and, in production, `ASAAS_API_URL` (all settings are in `conf.py`).
4. Run `python manage.py migrate`, set up the Asaas webhook and schedule the three commands.

The app imports itself with relative paths, so it can live in a subpackage: set `name` in `apps.py` to the new path and keep the label `billing`.

Full documentation: https://github.com/railson-al/asaas_saas_subscription_integration
