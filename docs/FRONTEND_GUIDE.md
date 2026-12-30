# Frontend Implementation Guide: Billing & Subscriptions

This guide demonstrates how your frontend (React, Vue, etc.) should interact with the Django billing API when users purchase subscriptions or make one-off payments.

## Prerequisites

All endpoints expect an `Authorization: Bearer <token>` header, since the users must be authenticated to subscribe or pay.

---

## 1. Subscribing to a Plan (Credit Card)

### Step 1: Subscribe

The API never receives card data. It creates the subscription and returns `invoice_url`, the Asaas page where the customer types the card. Collecting the card in your own page (Asaas tokenization) is not supported by this backend.

**Frontend Request:**

```bash
curl -X POST http://localhost:8000/api/billing/subscribe/ \
-H "Authorization: Bearer <your_access_token>" \
-H "Content-Type: application/json" \
-d '{
    "plan_id": "c92f1b8a-...",
    "billing_type": "CREDIT_CARD",
    "cycle": "MONTHLY",
    "cpf_cnpj": "12345678909"
}'
```

**Response:**

```json
{
    "message": "Subscription created successfully",
    "subscription_id": "ab12...",
    "asaas_subscription_id": "sub_12345",
    "invoice_url": "https://sandbox.asaas.com/i/..."
}
```

`invoice_url` can be missing if Asaas did not answer in time. The subscription still exists; do not send the request again.

### Step 2: Payment and confirmation

A `201` means the subscription was created, not that it was paid. It is still `PENDING` at this point:

1. Send the customer to `invoice_url` to pay.
2. Show a "waiting for payment" screen and poll `GET /api/billing/me/` until `status` is `ACTIVE`.

Access starts when Asaas confirms the card charge. Only show the success screen after `ACTIVE`.

---

## 2. Subscribing to a Plan (Pix)

Pix subscriptions require the user to scan a QR code to activate the first month.

### Step 1: Subscribe

The frontend sends the subscription request for `PIX`.

**Frontend Request:**

```bash
curl -X POST http://localhost:8000/api/billing/subscribe/ \
-H "Authorization: Bearer <your_access_token>" \
-H "Content-Type: application/json" \
-d '{
    "plan_id": "c92f1b8a-...",
    "billing_type": "PIX",
    "cycle": "MONTHLY",
    "cpf_cnpj": "12345678909"
}'
```

**Response:**

```json
{
    "message": "Subscription created successfully",
    "subscription_id": "ab12...",
    "asaas_subscription_id": "sub_12345",
    "invoice_url": "https://sandbox.asaas.com/i/...",
    "pix": {
        "encodedImage": "iVBORw0KGgo...",
        "payload": "00020101021226...",
        "expirationDate": "2026-03-06 23:59:59"
    }
}
```

### Step 2: Display QR Code

`encodedImage` is a base64 PNG without the `data:` prefix:

```html
<!-- React -->
<img src={`data:image/png;base64,${response.pix.encodedImage}`} alt="Pix QR Code" />
<p>Copy Paste Code: {response.pix.payload}</p>
```

`pix` can be missing if Asaas failed to generate the QR code. The subscription exists: ask for the code again with `GET /api/billing/pix/pending/` or send the customer to `invoice_url`.

### Step 3: Poll for the payment

The user will pay on their phone. Once they pay, Asaas sends a webhook to your Django backend, which updates the local DB.
Poll `GET /api/billing/me/` every few seconds until `status` changes from `PENDING` to `ACTIVE`, then show the success page.

---

## 3. One-off Payments (Pix)

For a single charge. By default the API charges the `value` sent by the client; a project that sells something with a fixed price must override that on the server (see `PaymentView.get_amount` in the README).

**Frontend Request:**

```bash
curl -X POST http://localhost:8000/api/billing/pay/ \
-H "Authorization: Bearer <your_access_token>" \
-H "Content-Type: application/json" \
-d '{
    "value": "150.00",
    "billing_type": "PIX",
    "description": "One-hour Consulting",
    "cpf_cnpj": "12345678909"
}'
```

**Response:**

```json
{
    "payment_id": "xy98...",
    "asaas_payment_id": "pay_987654",
    "invoice_url": "https://sandbox.asaas.com/i/...",
    "pix": {
        "encodedImage": "iVBORw0KGgo...",
        "payload": "00020101021226..."
    }
}
```

*Display the QR Code exactly as shown in the Subscription Pix example.*

---

## 4. Handling Access Denied (Feature Limits)

When a user tries to access a feature they haven't paid for, the backend will return a `403 Forbidden` error.

**Frontend Example:**

```javascript
async function createCampaign() {
  const response = await fetch('/api/campaigns/', {
    method: 'POST',
    headers: { 'Authorization': `Bearer ${token}` }
  });

  if (response.status === 403) {
    // The user doesn't have an active subscription, or reached their plan limit.
    // Show a modal: "Upgrade to Pro to create more campaigns!"
    showUpgradeModal();
  }
}
```

---

## 5. Checking Subscription Status

To check if the current logged-in user has an active subscription and what their plan details are.

**Frontend Request:**

```bash
curl -X GET http://localhost:8000/api/billing/me/ \
-H "Authorization: Bearer <your_access_token>"
```

**Response (with active subscription):**

```json
{
    "id": "subscription-uuid",
    "status": "ACTIVE",
    "billing_type": "PIX",
    "cycle": "MONTHLY",
    "next_due_date": "2026-04-06",
    "plan": {
        "id": "plan-uuid",
        "name": "Pro Plan",
        "monthly_price": "49.90",
        "yearly_price": "499.00",
        "features": {
            "max_campaigns": 10
        }
    }
}
```

**Response (no subscription):**

```json
{
    "status": "no_subscription"
}
```

---

## 6. Errors

Billing endpoints return `{"error": "..."}`. Invalid input also has `fields`, with a list of messages per field:

```json
{
    "error": "Invalid input.",
    "fields": {"cycle": ["\"monthly\" is not a valid choice."]}
}
```

| Status | Meaning |
| --- | --- |
| 400 | Invalid input (`fields` present), or Asaas rejected the data |
| 401 | Missing or expired token (the body comes from the authentication class, with `detail`) |
| 404 | Plan not found, or no unpaid Pix charge |
| 409 | The user already has this same subscription, or it changed during the request. Reload `/api/billing/me/` before trying again |
| 503 | Asaas did not answer correctly. Do not retry automatically (see below) |

After a 503 on `subscribe/` or `pay/`, nothing was saved, but in rare cases Asaas may have created the charge. Let the user decide to try again, and never resend the request in a loop: each attempt can create another charge. If the user got an invoice from Asaas by email, they should contact support instead of paying twice.

`billing_type` and `cycle` must be uppercase: `PIX` or `CREDIT_CARD`, `MONTHLY` or `YEARLY`.
