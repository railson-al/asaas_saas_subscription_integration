# 04. Background Tasks Specification

## Objective

Ensure local database state is synchronized with Asaas accurately, catching any edge cases missed by webhooks, and automatically managing subscription statuses.

## Requirements

1. **Daily Sync Task**:
    - Runs once every 24 hours.
    - Queries Asaas for Subscriptions or Payments that should have been updated but weren't (e.g., missed webhooks).
    - Applies the status of each remote payment and closes subscriptions that ended in Asaas. `next_due_date` is derived from the payments; the remote `nextDueDate` is not copied, because it moves forward even when nobody paid.
    - Processes stored webhook events that are still pending and deletes events older than 90 days.

2. **Access Revocation Task (Grace Period Checker)**:
    - Runs periodically (e.g., every hour or daily).
    - Checks `Subscription` records where `status = ACTIVE` AND `next_due_date < (Today - GracePeriod)`.
    - If found, changes the status to `PAST_DUE`, immediately restricting user access as defined in the Permissions spec.

3. **Pending Pix Expiration Task**:
    - Runs periodically.
    - Checks pending Pix payments and copies their status from Asaas: `OVERDUE` when the due date passed, `CANCELED` when the charge was deleted.

## Tech Stack

- Django management commands, scheduled with cron or with the task runner the project already has.
- Tasks should be idempotent and handle potential network failures to Asaas gracefully.
