# Changelog

## 0.2.0

Reliability release. Read "Upgrading" before deploying it over 0.1.0.

### Fixed

- Card subscriptions become `ACTIVE` on `PAYMENT_CONFIRMED`. Before, customers waited about 32 days, until `PAYMENT_RECEIVED`.
- The webhook returns 500 when it fails to store or process an event, so Asaas delivers it again. Before, errors were hidden behind a 200 and the event was lost.
- `cycle` and `billing_type` accept only the exact uppercase values. Before, `"monthly"` or any other text was charged the yearly price.
- `/pay/` rejects zero, negative and malformed values and unknown billing types.
- `/subscribe/` no longer fails when the webhook creates the payment first, and events that arrive before the local row are kept and replayed.
- Charges and subscriptions carry our id as `externalReference`. If Asaas times out after creating one, the app finds and uses it instead of leaving it orphaned.
- `next_due_date` is updated when a payment is made. Before, it was not, and `revoke_expired_access` could revoke customers who had paid.

### Changed

- `next_due_date` means "paid through" and is derived from the payments. `sync_asaas_subscriptions` no longer copies `nextDueDate` from Asaas.
- A refund or chargeback of the current period moves the subscription to `PAST_DUE`.
- `SUBSCRIPTION_DELETED` and `SUBSCRIPTION_INACTIVATED` cancel the subscription. `SUBSCRIPTION_CANCELED`, which Asaas does not send, is ignored.
- `check_feature_limit` requires an `ACTIVE` subscription.
- `check_expired_pix` marks an overdue charge as `OVERDUE` instead of `CANCELED`, because it can still be paid.
- `/pix/pending/` returns the oldest unpaid charge, including overdue ones, instead of the furthest pending one.
- Errors are `{"error": "...", "fields": {...}}`, including 404s and the plan endpoints, and no longer include the text returned by Asaas. Asaas 400 becomes 400; any other failure is 503.
- `/subscribe/` returns 409 if the subscription changed during the request, or if the user already has an active subscription with the same plan, cycle and billing type.
- Deleting a plan in use returns 409 instead of a server error.
- A QR code failure no longer turns a created charge into an error.
- `cpf_cnpj` is validated: 11 digits, or 14 characters including the alphanumeric CNPJ. Punctuation is accepted.
- The default API URL is `https://api-sandbox.asaas.com/v3`.
- `STATUS_CHOICES`, `BILLING_TYPE_CHOICES` and `CYCLE_CHOICES` were replaced by `TextChoices` classes in `billing.models`, and `asaas_service.create_customer` by `ensure_customer`. The unused `update_subscription` was removed.

### Added

- `Customer` (one Asaas customer per user, reused), `WebhookEvent`, `Payment.subscription`, and the payment statuses `CONFIRMED` and `CHARGEBACK`.
- `invoice_url` in the responses of `/subscribe/` and `/pay/`.
- `PaymentView.get_amount`, to set the price on the server.
- System checks for missing or weak Asaas settings.
- Installable package, MIT license, and CI on Django 5.2, 6.0 and 6.1 with SQLite and PostgreSQL.

### Upgrading

Payments saved by 0.1.0 are not linked to a subscription, and some paying customers may be marked `PAST_DUE`. The sync command fixes both, so the order matters:

1. Stop the scheduled `revoke_expired_access`.
2. Deploy and run `python manage.py migrate`.
3. Run `python manage.py sync_asaas_subscriptions`. Check that no "Failed to sync" line was logged; run it again if there was one.
4. Update the events selected in the Asaas webhook (list in the README).
5. Only then enable `revoke_expired_access` again.

## 0.1.0

First version: plans, subscriptions, one-off payments and webhooks.
