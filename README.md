# Asaas billing for Django

A reusable Django app that adds subscriptions and one-off payments through [Asaas](https://www.asaas.com/), a Brazilian payment gateway. It gives a Django REST Framework project the endpoints to subscribe and pay with Pix or credit card, receives the Asaas webhooks, and tells your code who has an active plan.

The app is the `billing` package. `core` is only a demo project to run it.

Requires Python 3.12+, Django 5.2+ and Django REST Framework.

## Use it in your project

### 1. Install

```bash
uv add "asaas-saas-subscription-integration @ git+https://github.com/railson-al/asaas_saas_subscription_integration"
# or
pip install "asaas-saas-subscription-integration @ git+https://github.com/railson-al/asaas_saas_subscription_integration"
```

This installs from the default branch. The `v0.2.0` tag is created after this version is merged; once it exists, add `@v0.2.0` to the end of the URL to pin it.

You can also copy the `billing/` folder into your project and change it freely. In that case install `djangorestframework` and `requests` yourself.

The package is called `billing`, so your project cannot have another top-level package or app label with that name.

### 2. Configure

```python
# settings.py
INSTALLED_APPS = [
    # ...
    'rest_framework',
    'billing',
]

ASAAS_API_KEY = os.environ['ASAAS_API_KEY']
ASAAS_WEBHOOK_TOKEN = os.environ['ASAAS_WEBHOOK_TOKEN']
ASAAS_API_URL = 'https://api.asaas.com/v3'  # production; the default is the sandbox
```

```python
# urls.py
urlpatterns = [
    # ...
    path('api/billing/', include('billing.urls')),
]
```

```bash
python manage.py migrate
```

| Setting | Default | |
| --- | --- | --- |
| `ASAAS_API_KEY` | empty | API key of your Asaas account |
| `ASAAS_WEBHOOK_TOKEN` | empty | Secret shared with the webhook, at least 32 characters. While empty, every webhook is rejected |
| `ASAAS_API_URL` | `https://api-sandbox.asaas.com/v3` | |
| `ASAAS_REQUEST_TIMEOUT` | `10` | Seconds |
| `ASAAS_GRACE_PERIOD_DAYS` | `3` | Days of access after an unpaid due date |
| `ASAAS_USER_AGENT` | package name | Identifies your application to Asaas |

The endpoints use the authentication classes of your project (`REST_FRAMEWORK['DEFAULT_AUTHENTICATION_CLASSES']`). Custom user models work, with or without a `username` field. Keep `USE_TZ = True` (the Django default), and set `TIME_ZONE = 'America/Sao_Paulo'` so due dates follow the Brazilian calendar.

Create the plans in the Django admin. `features` is a JSON object with your limits, for example `{"max_projects": 5}`.

### 3. Set up the webhook

In the Asaas dashboard, create a webhook with:

- **URL:** `https://<your-host>/api/billing/webhooks/asaas/`
- **Token:** the value of `ASAAS_WEBHOOK_TOKEN`
- **Delivery:** sequential
- **Events:**
  - `PAYMENT_CREATED`, `PAYMENT_UPDATED`, `PAYMENT_CONFIRMED`, `PAYMENT_RECEIVED`, `PAYMENT_OVERDUE`
  - `PAYMENT_DELETED`, `PAYMENT_RESTORED`, `PAYMENT_REFUNDED`
  - `PAYMENT_CHARGEBACK_REQUESTED`, `PAYMENT_CHARGEBACK_DISPUTE`, `PAYMENT_AWAITING_CHARGEBACK_REVERSAL`
  - `SUBSCRIPTION_DELETED`, `SUBSCRIPTION_INACTIVATED`

Other events are answered with 200 and ignored.

### 4. Schedule the commands

```cron
0 3 * * *  python manage.py sync_asaas_subscriptions
0 4 * * *  python manage.py revoke_expired_access
0 * * * *  python manage.py check_expired_pix
```

- `sync_asaas_subscriptions` recovers missed webhooks from the Asaas API, and deletes stored events older than 90 days.
- `revoke_expired_access` moves `ACTIVE` subscriptions to `PAST_DUE` when the grace period ends. Without it, a customer who stops paying keeps access.
- `check_expired_pix` updates Pix charges that are still pending.

### 5. Protect your views

```python
from billing.permissions import HasActiveSubscription, check_feature_limit

class CreateProjectView(APIView):
    permission_classes = [HasActiveSubscription]

    def post(self, request):
        if not check_feature_limit(request.user, 'max_projects', request.user.projects.count()):
            return Response({'error': 'Plan limit reached.'}, status=403)
        ...
```

A limit of `-1` means unlimited, and a feature missing from the plan counts as zero.

### 6. Set the price of one-off payments on the server

**By default `/pay/` charges the amount sent by the client.** That is fine for donations or account credits. If the payment buys something with a price, a user could pay 0.01 for it, so override `get_amount`:

```python
from rest_framework import serializers
from billing.views import PaymentView

class ProductSerializer(serializers.Serializer):
    product_id = serializers.PrimaryKeyRelatedField(queryset=Product.objects.all())

class ProductPaymentView(PaymentView):
    def get_amount(self, request, data):
        return self.validate(ProductSerializer)['product_id'].price
```

`validate` answers an unknown product with the same 400 error format as the other fields.

Route your view before `billing.urls`, on the same path, so the default one is not reachable:

```python
path('api/billing/pay/', ProductPaymentView.as_view()),
path('api/billing/', include('billing.urls')),
```

### Upgrading from 0.1.0

Run `migrate`, then `sync_asaas_subscriptions`, and only then enable `revoke_expired_access` again. The reason and the full steps are in the [changelog](CHANGELOG.md#upgrading).

## API

Paths are relative to where you include `billing.urls`.

| Method | Path | Access | Purpose |
| --- | --- | --- | --- |
| GET | `plans/` | public | List plans. Staff can also create, edit and delete |
| GET | `me/` | user | Subscription of the current user |
| POST | `subscribe/` | user | Subscribe, or change plan |
| POST | `pay/` | user | One-off payment |
| GET | `pix/pending/` | user | QR code of the oldest unpaid Pix charge, overdue or not |
| POST | `webhooks/asaas/` | Asaas token | Receive events |

```bash
curl -X POST http://localhost:8000/api/billing/subscribe/ \
  -H "Authorization: Bearer <token>" -H "Content-Type: application/json" \
  -d '{"plan_id": "<uuid>", "billing_type": "PIX", "cycle": "MONTHLY", "cpf_cnpj": "<CPF or CNPJ>"}'
```

```json
{
    "message": "Subscription created successfully",
    "subscription_id": "<uuid>",
    "asaas_subscription_id": "sub_123",
    "invoice_url": "https://sandbox.asaas.com/i/123",
    "pix": {"encodedImage": "<base64 PNG>", "payload": "000201...", "expirationDate": "2027-01-31 23:59:59"}
}
```

`pay/` takes `value`, `billing_type`, `cpf_cnpj` and an optional `description`, and returns `payment_id`, `asaas_payment_id`, `invoice_url` and `pix`. For cards, send the customer to `invoice_url`: card data never passes through this API.

A `201` means the charge exists, not that it was paid. Poll `me/` until the status is `ACTIVE`. Errors are `{"error": "...", "fields": {...}}`. The [front-end guide](docs/FRONTEND_GUIDE.md) covers both flows and every status code.

## How it stays correct

- **One place changes state.** Webhooks, API polling and views all go through `apply_payment` in [`billing/services/state.py`](billing/services/state.py). Payment status only moves along a transition table, so duplicated and late events do nothing.
- **Access follows payments.** `next_due_date` is the date the customer has paid through, calculated from the paid charges. A refund or chargeback of the current period removes access; one of an older period does not.
- **Events are stored before they are processed.** If processing fails, the answer is 500 and Asaas delivers again. If the local row does not exist yet, the event waits and is replayed when the row is saved.
- **Concurrent requests are serialized** with row locks. Two simultaneous subscribe requests end with one subscription, and the other one is canceled in Asaas.
- **An ambiguous failure is checked.** Charges and subscriptions are created with our own id as `externalReference`. If Asaas times out or returns a 5xx, the app looks that id up once and uses the object if it was created.
- **Little personal data is kept.** The CPF/CNPJ is sent to Asaas and not stored, stored events contain only the five payment fields the app uses, and Asaas error messages go to the server log, not to the client.

## Run the demo

```bash
cp .env.example .env    # set DJANGO_SECRET_KEY and the Asaas sandbox values
uv sync
uv run python manage.py migrate
uv run python manage.py createsuperuser
uv run python manage.py runserver
```

It uses SQLite by default; set `DATABASE_URL` to use PostgreSQL. Get a JWT from `POST /auth/token/`. To receive webhooks locally you need a public URL, for example from a tunnel.

```
billing/            the reusable app
  services/         Asaas client, state transitions, webhook events
  views/            endpoints
  management/       scheduled commands
  tests/
core/               demo project (settings, JWT, URLs)
specs/payments/     specifications the app was built from
docs/               front-end guide
```

## Tests

```bash
uv run python manage.py test billing
```

Asaas is replaced by a fake at the HTTP level, so no network or credentials are needed. The concurrency tests use real threads and row locks, and are skipped on SQLite. To include them:

```bash
DATABASE_URL=postgres://user:password@localhost:5432/postgres uv run python manage.py test billing
```

CI runs everything on Django 5.2, 6.0 and 6.1, with SQLite and PostgreSQL. It also installs the built wheel in an empty project, and runs the tests of a copied folder.

## Limits

Before production:

- Version 0.2.0 has been tested against a fake Asaas, not yet against the real sandbox. Test the full flow there first.
- Use PostgreSQL. SQLite has no row locks, and MySQL was not tested.

Not handled:

- If creating a charge or subscription times out and the lookup also fails, or Asaas only shows the object later, it stays in Asaas without a local row and a retry creates another one. The server log has its `externalReference`; cancel it in Asaas.
- Partial refunds, and `PAYMENT_RECEIVED_IN_CASH_UNDONE`: if you undo a cash payment in Asaas, correct the payment and the subscription in the admin.
- A missed webhook of a one-off card payment. The commands recover subscriptions and pending Pix charges only.
- Deleting a user does not cancel anything in Asaas. Cancel the subscription there first, or the customer keeps being billed.
- Payments created in the Asaas dashboard, unless they belong to a known subscription.

Billing rules to know:

- Changing plans charges the full price of the new plan, and access waits for its first payment.
- The period starts at the due date, not at the payment date. A first payment made more than one cycle plus the grace period late does not activate the subscription.
- A canceled subscription loses access immediately, even if the period was paid. Users have no endpoint to cancel; cancel in Asaas.

In the admin, an unprocessed `SUBSCRIPTION_DELETED` event is normal after a plan change: the old row no longer exists. It is kept because the same event can also arrive before a new row is saved. The sync command deletes it after 90 days.

## License

[MIT](LICENSE)
