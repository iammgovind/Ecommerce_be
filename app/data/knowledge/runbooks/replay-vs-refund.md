# Runbook: Replay or refund?

## Decision rule
For each charged customer with no order, look at the event bus record:
- Event is DEAD_LETTERED and has a payload: **replay** it so the order service creates the order. The customer gets what they paid for.
- Event is EXPIRED (payload purged by retention): replay is impossible. **Refund** the full amount.
- Never do both for the same payment. A customer must not receive goods and a refund.

## Safety rules
- Always run the tool with dry_run first and read the checks it reports.
- Every write is idempotent per payment (replay:<payment_id>, refund:<payment_id>). Repeating a call does nothing.
- Duplicate events for one payment must produce one order. Replay one, the duplicate is acknowledged.
- Never refund a payment that already has an order or was already refunded.
- Execute only an approved plan, in small batches, and verify after each batch.
