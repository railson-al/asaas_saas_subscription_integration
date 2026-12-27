# 01. Payment Methods Specification

## Objective

Implement Pix and Credit Card payment options using Asaas API to handle one-off charges or initial subscription payments.

## Asaas Endpoints Used

- `POST /v3/payments`: Create a new payment.
- `GET /v3/payments/{id}/pixQrCode`: Get Pix QR Code after payment creation.

## Requirements

1. **Payload Structure for Pix**:
    - `customer`: Asaas Customer ID
    - `billingType`: `"PIX"`
    - `value`: Payment amount
    - `dueDate`: Date the payment is due
    - *Expected Flow*: The system creates the payment, fetches the Pix QR code payload using the `id`, and returns it to the frontend for the user to scan.

2. **Payload Structure for Credit Card**:
    - `customer`: Asaas Customer ID
    - `billingType`: `"CREDIT_CARD"`
    - `value`: Payment amount
    - `dueDate`: Date the payment is due
    - *Expected Flow*: The system creates the payment and returns Asaas' `invoiceUrl`, where the customer types the card. Card data never reaches this API. The result arrives by webhook: `PAYMENT_CONFIRMED` when the card is approved, `PAYMENT_RECEIVED` when the money settles about 32 days later.

3. **Database Models Needed**:
    - `Payment`:
        - `id` (UUID)
        - `user` (FK)
        - `subscription` (FK, null for one-off payments)
        - `asaas_payment_id` (String)
        - `value` (Decimal)
        - `billing_type` (Choices: PIX, CREDIT_CARD)
        - `status` (Choices: PENDING, CONFIRMED, RECEIVED, OVERDUE, REFUNDED, CHARGEBACK, CANCELED)
        - `due_date` (Date)
        - `created_at` (DateTime)
        - `updated_at` (DateTime)

## Error Handling

- Invalid input returns 400 with a message per field, before any call to Asaas.
- The reason of an Asaas error is logged on the server; the client gets a generic message.
- After a timeout or 5xx when creating a charge, look it up once by `externalReference` (the local id) and use it if it exists.
- Other external API failures should throw 503 Service Unavailable and suggest retrying.
