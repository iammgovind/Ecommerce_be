# Runbook: Payments captured but orders missing

## When to use
Customers report being charged but receiving no order or confirmation. Dashboards show payments continuing while orders flatline.

## Steps
1. Find the start time: search order-service ERROR logs and note the first error.
2. Check recent releases (list deployments) and compare the release time with the first error.
3. Read the release diff for config, event schema and file changes touching payments or orders.
4. List CAPTURED payments in the affected window with get_payments.
5. Check which of those payment ids have an order using get_orders with payment_ids (batch up to 200). Payments missing from the result have no order.
6. Check the event bus for those payments with get_events. DEAD_LETTERED events keep their payload; EXPIRED events do not.

## Watch out for
- Orders created late by the retry job: these are already healed, do not recover them.
- Payments already refunded by support: do not refund twice.
- FAILED and PENDING payments: the customer was never charged.
- A database slowdown in the same window is not automatically the cause. Confirm with evidence before acting on it.
