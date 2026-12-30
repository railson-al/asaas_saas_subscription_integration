# 03. Plan-based Permissions and Feature Validation

## Objective

Implement fine-grained access control so users can only access endpoints and features corresponding to their active `Plan`.

## Requirements

1. **Plan Feature Definition**:
    - Use a JSONB field (`JSONField` in Django, assuming PostgreSQL is used) on the `Plan` model to store feature limits and booleans.
    - JSONB provides high performance, flexibility to add new features without schema migrations, and allows efficient querying.
    - Ex: `features = {"max_projects": 3, "can_export_pdf": false}` vs `features = {"max_projects": -1, "can_export_pdf": true}`.

2. **Validation Layer**:
    - **Middleware or Base View Permission**:
        - Create a custom DRF `BasePermission` or view decorator (e.g., `HasActiveSubscription`, `HasFeatureX`).
        - The permission checks if `request.user.subscription.status == 'ACTIVE'`.
    - **Usage Limits**:
        - Before creating a new resource (e.g., a Project), check `current_project_count < limit`.

3. **Grace Period**:
    - Define a grace period policy (e.g., 3 days after `next_due_date`).
    - Status transitions from `ACTIVE` to `PAST_DUE` when the grace period ends, or at once when the payment of the current period is refunded or charged back.
    - `HasActiveSubscription` and `check_feature_limit` both require `ACTIVE`. A blocked request gets `403`; anything softer for `PAST_DUE` is up to the project.

4. **Integration details**:
    - `Subscription` model holds a cached status.
    - Permissions class exclusively checks this local status to avoid making synchronous requests to Asaas during normal operation.
