# Runbook: Customer communication

## Who gets a message
- ORDER_RECOVERED: customers whose order was created by our recovery replay.
- REFUND_ISSUED: customers refunded by our recovery. Quote the refund reference and the 3 to 5 business day timeline.

## Who does not
- Customers whose order was created by the normal flow or the retry job.
- Customers refunded earlier by support: they were already told.
- Customers with failed or pending payments: they were never charged.

## Rules
Preview with dry_run first. Messages are sent once per customer and template. Link them to the incident ticket.
