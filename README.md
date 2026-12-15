# Asaas SaaS Subscription Integration

Django REST API that adds paid plans to a SaaS product using the [Asaas](https://www.asaas.com/) payment gateway, popular in Brazil. Users subscribe to a plan monthly or yearly, pay with Pix or credit card, and Asaas webhooks keep the local database in sync with what was actually paid.

## What it does

- **Plans with feature limits:** each plan has monthly and yearly prices and a JSON `features` object (for example `{"max_projects": 5}`), checked in code with `check_feature_limit`.
- **Subscriptions:** creates the Asaas customer and subscription, stores it locally as `PENDING` and, for Pix, returns the first charge's QR code right away.
- **One-off payments:** single Pix or credit card charges, with the Pix QR code in the response.
- **Webhooks:** `PAYMENT_CREATED`, `PAYMENT_RECEIVED`, `PAYMENT_OVERDUE`, `PAYMENT_REFUNDED` and `SUBSCRIPTION_CANCELED` update payments and subscriptions. Requests are authenticated with the Asaas access token header, and repeated deliveries don't duplicate payments.
- **Access control:** a DRF permission, `HasActiveSubscription`, protects endpoints that need a paid plan. Only staff can create or change plans.
- **Scheduled jobs:** management commands that catch missed webhooks, move expired subscriptions to `PAST_DUE` after a grace period, and settle abandoned Pix charges.

## Stack

Python 3.12, Django 6, Django REST Framework, Simple JWT, django-cors-headers, `requests` for the Asaas API (with timeouts), SQLite for local development, and `uv` for dependencies.

## How it was built

The project was written spec-first: [`specs/payments/`](specs/payments/) holds the specifications for payment methods, subscriptions, permissions, background jobs and webhooks, written before the code. [`billing/README.md`](billing/README.md) documents the API with request and response examples, and [`docs/FRONTEND_GUIDE.md`](docs/FRONTEND_GUIDE.md) explains how a front end consumes it.

## Project layout

```
core/                 Django project: settings, URLs, JWT auth, /me endpoint
billing/
  models.py           Plan, Subscription, Payment
  services/           Asaas API client (customers, payments, subscriptions, Pix QR codes)
  views/              plans, subscriptions, payments, pending Pix, webhooks
  permissions.py      HasActiveSubscription, IsAdminOrReadOnly, check_feature_limit
  management/         scheduled sync and clean-up commands
  tests.py            API, webhook, permission and service tests (Asaas mocked)
specs/payments/       specifications written before the code
docs/                 front-end integration guide
```

## API

| Method | Path | Auth | Purpose |
| --- | --- | --- | --- |
| POST | `/auth/token/` | none | Get a JWT access and refresh token |
| GET | `/api/billing/plans/` | none | List plans (staff can create and edit) |
| GET | `/api/billing/me/` | JWT | Current user's subscription |
| POST | `/api/billing/subscribe/` | JWT | Subscribe to a plan (Pix or credit card); changing plans cancels the previous subscription in Asaas |
| POST | `/api/billing/pay/` | JWT | One-off payment |
| GET | `/api/billing/pix/pending/` | JWT | QR code of the latest pending Pix charge |
| POST | `/api/billing/webhooks/asaas/` | Asaas token | Receive Asaas events |

## Running locally

```bash
cp .env.example .env          # then set DJANGO_SECRET_KEY and your Asaas sandbox keys
uv sync
uv run python manage.py migrate
uv run python manage.py createsuperuser
uv run python manage.py runserver
```

In the Asaas sandbox dashboard, point the webhook to `https://<your-host>/api/billing/webhooks/asaas/` and use the same token as `ASAAS_WEBHOOK_TOKEN`.

## Tests

```bash
uv run python manage.py test billing
```

The tests mock the Asaas client, so they run without network access or Asaas credentials.

## Status

A working integration against the Asaas sandbox, built as a reusable billing module for SaaS products. Before production it needs PostgreSQL, a task scheduler for the management commands, and HTTPS settings for the deployment.
