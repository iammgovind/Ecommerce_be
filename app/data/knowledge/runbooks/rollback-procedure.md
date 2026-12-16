# Runbook: Rolling back a release

## When
A release is confirmed as the cause: errors start shortly after it and the diff explains them. Roll back before recovering data, otherwise new customers keep getting hurt.

## Steps
1. Get approval from the incident commander.
2. Redeploy the previous version listed in the diff (previous_version).
3. Watch the payments versus orders chart: orders should resume within minutes.
4. Record the rollback in the incident ticket timeline.

## After
Keep the broken version blocked until a fix and a contract test exist. Recover affected customers using the replay-vs-refund runbook.
