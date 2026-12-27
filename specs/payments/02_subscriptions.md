# 02. Subscriptions Specification

## Objective

Implement monthly and yearly recurring billing cycles via Asaas Subscriptions to provide automated access to SaaS plans.

## Asaas Endpoints Used

- `POST /v3/subscriptions`: Create a new subscription.
- `PUT /v3/subscriptions/{id}`: Update an existing subscription.
- `DELETE /v3/subscriptions/{id}`: Cancel a subscription.

## Requirements

1. **Create Subscription Payload**:
    - `customer`: Asaas Customer ID
    - `billingType`: `"PIX"` or `"CREDIT_CARD"`
    - `nextDueDate`: Start date of the cycle
    - `value`: Cost of the plan
    - `cycle`: `"MONTHLY"` or `"YEARLY"`

2. **Database Models Needed**:
    - `Plan`:
        - `id` (UUID)
        - `name` (String)
        - `monthly_price` (Decimal)
        - `yearly_price` (Decimal)
        - `features` (JSON / M2M)
    - `Customer`: the Asaas customer id of a user. The CPF/CNPJ is never stored.
    - `Subscription`:
        - `id` (UUID)
        - `user` (one to one)
        - `plan` (FK)
        - `asaas_subscription_id` (String)
        - `status` (Choices: PENDING, ACTIVE, PAST_DUE, CANCELED, EXPIRED)
        - `billing_type` (Choices: PIX, CREDIT_CARD)
        - `cycle` (Choices: MONTHLY, YEARLY)
        - `next_due_date` (Date): paid through this date, derived from the payments

3. **Upgrades / Downgrades flow**:
    - Create the new Asaas subscription at full price. Proration is not implemented.
    - Cancel the old Asaas subscription. If that fails, cancel the new one and keep the old one.
    - Replace the local `Subscription` row.

4. **Status Sync**:
    - Every subscription starts `PENDING`, for Pix and for card, until its first payment is `CONFIRMED` or `RECEIVED`.
    - An `ACTIVE` subscription in Asaas only means it exists, never that it was paid.
