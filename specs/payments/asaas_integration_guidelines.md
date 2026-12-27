# Asaas Payment Integration Guidelines

## Overview

This document outlines the specifications and guidelines for integrating Asaas into the SaaS platform to handle payments, subscriptions, and webhooks.

## 1. Supported Payment Methods

The platform will support two distinct billing types natively handled by Asaas:

- **Pix** (`billingType: PIX`): Instant payments with dynamic QR codes.
- **Credit Card** (`billingType: CREDIT_CARD`): The customer types the card on the Asaas invoice page.

When creating a payment (`POST /v3/payments`) or a subscription (`POST /v3/subscriptions`), the `billingType` parameter must be explicitly passed.

## 2. Subscription Plans (Monthly & Yearly)

The application will offer recurring billing via Asaas Subscriptions (`POST /v3/subscriptions`).

- **Cycles**: Subscriptions should be created with `cycle: MONTHLY` or `cycle: YEARLY` depending on the user's selected plan.
- **Upgrades/Downgrades**: Managed by creating a new subscription and canceling the old one, without proration.

## 3. Plan-based Permissions and Feature Validation

Access control should be tied to the active subscription plan:

- **Local State**: The app must mirror the user's plan and payment status locally in the database.
- **Features & Limits**: Permissions to access specific features (e.g., maximum campaigns, SLAs) must be validated against the active plan stored locally before fulfilling user requests.
- **Grace Periods**: Implement a grace period for overdue payments before revoking access.

## 4. Background Tasks & Monitoring

To ensure the local state is consistent with Asaas:

- **Daily Sync Task**: A scheduled command should run daily to check for overdue subscriptions or edge-case sync failures.
- **Access Revocation Task**: A task should automatically downgrade or block users when their payment stays `OVERDUE` beyond the allowed grace period, or if the subscription gets `CANCELED`.

## 5. Webhook Processing

The app must expose an endpoint to process Asaas Webhooks to keep the state synchronized in real-time.

- **Payment Events**: Listen for creation, confirmation, receipt, overdue, refund, chargeback and deletion. The full list is in [05_webhooks.md](05_webhooks.md).
- **Subscription Events**: Listen for changes in subscription statuses to activate or deactivate plan features immediately.
- **Idempotency**: Webhook processing must be idempotent. The event is stored first and processed in the same request; an unexpected failure returns `500` so Asaas retries.

