# Runbook: Consumer rejects events after a schema change

## Symptoms
Order-service logs "Event rejected: missing required field cart_id". Events pile up in the dead-letter queue with attempts exhausted. The payload uses a renamed field (for example cartId, schema 2.0) while the consumer still requires the old name (cart_id, schema 1.0).

## Confirm
Read the release diff: a schema change on payments.captured renaming a field confirms the cause.

## Recover
1. Dry-run replay_event on one parked event without a transform. It reports the payload check failing and suggests a transform.
2. Dry-run again with transform cartId_to_cart_id. All checks should pass.
3. Replay one event for real as a canary and verify the order exists.
4. Continue in batches, verifying after each.

## Prevent
Roll back or hotfix the producer, and add a contract test between producer and consumer.
