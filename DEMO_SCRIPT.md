# Demo script: Checkout Incident Recovery Agent (about 10 minutes)

## Before you start (2 minutes, not part of the 10)

1. Start MySQL, then the API from `D:\Ecommerce\Ecommerce_be`:
   `.\.venv\Scripts\python.exe -m uvicorn app.main:app`
   The first start downloads a small embedding model and builds the knowledge index, so allow a minute. Open http://localhost:8000/docs to confirm it is up.
2. Logins (all synthetic):

   | Role | Email | Password | Used for |
   |---|---|---|---|
   | OPERATOR | operator@example.com | Operator12345 | starts the investigation, presses execute |
   | ADMIN | admin@example.com | Admin12345 | approves the plan, resets data |

3. Dress rehearsal, once, the day before and again an hour before:
   `.\.venv\Scripts\python.exe -m scripts.run_demo --inject-failure --fresh-memory`
   It must end with `0 failed`. If it does, everything below will work.
4. For the live demo choose one way to present:
   - **Runner in a terminal** (simplest): `python -m scripts.run_demo --pause --inject-failure --fresh-memory`, press Enter between moments.
   - **Your React app** driving the same endpoints, with the terminal as a backup.

## The story in one breath (30 seconds)

"At 9:00 we released checkout v2.14.0. At 9:15 customers started paying but no orders appeared. An AI agent investigates, proves the cause, proposes a fix, waits for a human to approve it, repairs 98 customers without ever charging or refunding anyone twice, verifies the result, and writes the post-mortem."

## Moment by moment

| # | Minutes | What you do | What to say | Your requirement |
|---|---|---|---|---|
| 1 | 0:30 | Reset the data | "Same synthetic data every time: 880 payments, 712 orders, 830 events. Nothing real." | Synthetic data and dummy connectors |
| 2 | 0:45 | Show the dashboard (`/summary`) | "Payments keep arriving. From 09:15, orders drop to zero. That gap is all a human sees." | Investigate |
| 3 | 2:30 | Start the investigation, watch the live stream | See the table below | Steps 1-5 |
| 4 | 1:00 | Show the plan | "98 customers, INR 557,994.00, six steps, a canary first. The agent already dry-ran it." | Step 6 |
| 5 | 1:00 | Try approving as the operator, then as the admin | "The person who started it cannot approve it. A second person does." | Step 7, human in the loop |
| 6 | 1:30 | Execute, with the injected failure | See the table below | Step 8, self-correction |
| 7 | 0:45 | Prove idempotency | "Press it again: nothing changes. Replay the same event: already done." | Idempotency |
| 8 | 1:00 | Close the incident, show the report | "Ticket resolved, post-mortem written, a lesson saved to memory." | Steps 9-10 |
| 9 | 0:30 | Show the scoreboard | "Every claim checked against an answer key: 16 passed, 0 failed." | Evaluation |

### Moment 3 in detail: what appears on the live stream

Say each line as it appears:

| What appears | What it proves |
|---|---|
| `[finding] From 09:15 payments continue but no orders are created` | Autonomous triage from the dashboard |
| `[memory_empty] No similar past incident in memory` | Memory (empty on the first run) |
| `[finding] First error at 09:15:04 in order-service: missing required field cart_id` | Log investigation |
| `[finding] Closest release before the first error: checkout v2.14.0, 15 minutes earlier` | Deployment history |
| `[finding] v2.14.0 changed: cart_id -> cartId; timeout 5s -> 2s; DB_POOL_SIZE 20 -> 30` | The diff holds the evidence and two red herrings |
| Retrieved knowledge (`event-schema-mismatch`, `INC-2025-031`) | RAG with citations |
| `H1 SUPPORTED (1.0)`, `H2 REJECTED (0.33)`, `H3 0.0`, `H4 0.0`, `H5 0.33` | Hypothesis validation, each from a real tool call |
| `[reconciliation_completed] 142 payments examined: 90 to replay, 8 to refund, 12 already healed, 10 already refunded, 22 not affected` | Three-way reconciliation in plain code, not guesswork |

Point out two things the audience will remember:
- **The database slowdown looked guilty** but started at 09:38, after orders had already stopped at 09:15, and there are zero timeout errors. The agent rejected it with evidence.
- **The timeout change looked plausible** (5s to 2s) but every one of the 120 errors is the same format rejection.

### Moment 4 in detail: the plan

Show `GET /incidents/RUN-0001/plan`:
- "Replay 90 orders (INR 514,549.00). Refund 8 payments (INR 43,445.00) because their event data expired. Leave 44 customers alone, and the plan says why."
- **Canary dry run:** "The agent tried a replay, was rejected, read the hint, and chose the fix `cartId_to_cart_id` on its own. This is self-correction before any money moves."
- **Risks with citations:** read one: "replay and refund tools refuse each other's customers, citing the replay-vs-refund runbook."

### Moment 5 in detail: the human

1. Press approve as the **operator**: refused, "Four eyes".
2. Optional variation to show control: **edit** the plan (hold the refunds, batches of 10). "An edit is not an approval: it creates version 2 and needs a fresh decision." Or **reject** it: nothing changes.
3. Approve as the **admin**. "Every decision is recorded with who, when, and the exact plan hash."

### Moment 6 in detail: execution with the injected failure

Arm it first: `POST /demo/inject-failure` (the runner does it with `--inject-failure`).
- Batches turn `verified` one at a time. Say: "Dry run first, then the real run, then a read-back check, every batch."
- `[action_failed] Replay of EVT-000727 refused`. Say: "A real failure mid-run."
- `[self_correction] The error names transform 'cartId_to_cart_id', which the approved plan already uses; retrying it once`. Say: "It looked the error up in the runbook, found a fix already allowed by the plan, and retried once. A fix outside the plan would have stopped the run for a human."
- Finish: `Execution completed and verified: 90 orders created, 8 refunds issued`.

### Moment 7: idempotency (the safety story)

Orders before 802, after 802. "The agent can crash, retry or be pressed twice and nobody is charged or refunded twice. Every action carries a key per payment."

### Moment 8: the report

Show `GET /incidents/RUN-0001/report`:
- Headline: "98 of 98 customers recovered (INR 557,994.00); nothing left open."
- Before and after buckets, safety record (0 duplicate orders), who approved.
- Recommendations (contract tests for event schemas, alert when payments continue but orders stop, canary releases, longer dead-letter retention), each citing a runbook or past incident.

## Your 10 requirements, covered

| # | Requirement | Where it shows |
|---|---|---|
| 1 | Investigate logs and deployment history | Moment 3: first error, closest release, diff |
| 2 | Retrieve runbooks and previous incidents | Moment 3: knowledge retrieval with citations |
| 3 | Reconcile payment, order and event records | Moment 3: the 142-payment reconciliation |
| 4 | Develop and validate root causes | Moment 3: five hypotheses with evidence for and against |
| 5 | Identify transactions eligible for recovery | The 90 and 8, checked payment by payment |
| 6 | Prepare a remediation plan | Moment 4 |
| 7 | Obtain human approval | Moment 5 |
| 8 | Execute the approved recovery | Moment 6 |
| 9 | Verify the outcome | Per-batch checks, the final reconciliation, the report |
| 10 | Recommend preventive improvements | Moment 8 |

## The "important to have" list, covered

| Capability | One-line proof |
|---|---|
| Autonomous reasoning | The agent chooses its own tools and finds the transform itself |
| RAG | Runbooks and incidents retrieved with scores and citations |
| Hypothesis validation | Five hypotheses, each tested by a real query, two rejected red herrings |
| Tool calling | 13 typed tools, every call logged (`GET /tool-calls`) |
| Memory | Run a second time: "I have seen something like this before: LSN-0001". It tests that cause first but still checks all five |
| Human in the loop | Four eyes, approve, reject, edit, hash-tied approval |
| Idempotency | Moment 7, plus 90 replay keys and 8 refund keys |
| Self-correction | The canary and the injected failure |
| Observability | Live stream, tool-call log, audit trail, `GET /metrics` |

## Showing memory (add 1 minute if time allows)

After the first run, run it again **without** `--fresh-memory`:
`python -m scripts.run_demo`
The second investigation prints: "I have seen something like this before: LSN-0001 ... I will test that cause first, but every hypothesis is still checked against today's evidence." The report then says whether the recalled cause was confirmed.

## Questions you may be asked

- **"Is the AI deciding who gets refunded?"** No. The money decisions are plain, tested code. The agent reasons about causes and chooses tools, but the buckets, amounts and safety checks are deterministic, and a human approves before anything changes.
- **"What if the agent is wrong?"** It must score at least 0.7 and lead by 0.2, otherwise it gathers more evidence once and then stops for a human. A recalled memory can never skip a check or raise a score.
- **"What if it crashes halfway?"** The run stops safely and can be resumed. Finished actions are recognised as already done.
- **"Is this real data?"** No. Everything is synthetic and the connectors are dummies, so real systems can replace them without changing the agent.
- **"Is a language model involved?"** Not yet in this version: the agent follows a scripted routine that reads real tool results. A free Gemini option can be added with the scripted agent as the fallback.

## If something goes wrong on the day

| Problem | Fix |
|---|---|
| The runner cannot log in | Is the API running? Check http://localhost:8000/health |
| The run ends `FAILED` or `STOPPED` | Read `error` on `GET /incidents/RUN-0001`; reset and rerun |
| Numbers differ from this script | Press reset (`POST /demo/reset`), then rerun; the data is deterministic |
| A previous demo is still in the data | Reset with `clear_memory` to also forget lessons |
| The first start is slow | It is downloading the embedding model once; later starts are fast |
| Execute says the plan is not approved | Approve first, as the admin, with the plan's current hash |

## After the demo

`python -m scripts.evaluate` prints the scoreboard again and exits non-zero if any check fails.
