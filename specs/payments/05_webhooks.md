# 05. Webhooks Specification

## Objective

Process incoming event webhooks from Asaas to update the local database in real-time, handling payments and subscriptions securely.

## Asaas Settings

- Configure standard webhook in the Asaas dashboard to point to `POST /api/billing/webhooks/asaas/`.
- Ensure a secure token is passed in headers to validate requests originating from Asaas.

## Requirements

1. **Endpoint**: `POST /api/billing/webhooks/asaas/`
    - Stores the event and commits, then processes it in a second transaction in the same request.
    - Answers `200` when the event was processed, is a duplicate, is of a type not handled, has no local row yet (it stays stored), or can never work (malformed body).
    - Answers `500` when storing or processing fails unexpectedly, so Asaas delivers it again.
    - Stores only the fields it uses. The raw payload can include a card token.

2. **Security validation**:
    - Check the provided headers (`asaas-access-token` for Asaas API V3 standard webhook config).
    - Reject unauthorized requests.

3. **Events to Handle**:
    - **Payments**:
        - `PAYMENT_CREATED`: create the local `Payment` as `PENDING`.
        - `PAYMENT_UPDATED`: copy value and due date while the payment is open.
        - `PAYMENT_CONFIRMED`, `PAYMENT_RECEIVED`: the payment is paid; activate the `Subscription`.
        - `PAYMENT_OVERDUE`: mark the `Payment`; access ends later, with the grace period.
        - `PAYMENT_REFUNDED`, `PAYMENT_CHARGEBACK_REQUESTED`, `PAYMENT_CHARGEBACK_DISPUTE`: undo the payment and revoke access if it paid for the current period.
        - `PAYMENT_AWAITING_CHARGEBACK_REVERSAL`: the chargeback was won; the payment is `CONFIRMED` again.
        - `PAYMENT_DELETED`, `PAYMENT_RESTORED`: cancel and reopen the `Payment`.
    - **Subscriptions**:
        - `SUBSCRIPTION_DELETED`, `SUBSCRIPTION_INACTIVATED`: mark the `Subscription` as `CANCELED`. (Asaas has no `SUBSCRIPTION_CANCELED` event.)

4. **Idempotency and order**:
    - An event id is processed once.
    - Payment status only moves along a fixed transition table, so a late event cannot undo a newer one.
    - An event that arrives before its local row is replayed after the row is saved.
