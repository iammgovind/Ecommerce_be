# Checkout Incident Recovery Agent: Architecture and Build Plan

## 1. Business scenario
A new checkout release (v2.14.0) was deployed at 09:00. From 09:15, customers report that **payment was deducted but no order was created**. The agent must investigate and recover the affected transactions. All data and connectors are synthetic and dummy.

## 2. Stack
| Layer | Choice |
|---|---|
| Backend | Python, FastAPI (this folder) |
| Frontend | Separate React + TypeScript app (consumes REST and SSE) |
| Auth | Register/login, single JWT access token (24 h, no refresh token), bcrypt password hashing, roles (ADMIN, OPERATOR, VIEWER) |
| API docs | Swagger/OpenAPI at `/docs` with a Bearer JWT "Authorize" button |
| Agent orchestration | LangGraph (state graph, checkpoints, interrupt for approval, loops for self-correction) |
| LLM | Pluggable: Gemini free tier, or deterministic Mock (no key). Set by `LLM_PROVIDER` |
| RAG | Chroma (local), with embeddings from Gemini or a local sentence-transformer |
| Data | MySQL 8, managed with MySQL Workbench (SQLAlchemy + Alembic migrations, PyMySQL driver). Holds users, synthetic payments, orders, events, logs, deployments, memory, audit, idempotency keys |
| Observability | Structured trace and audit log, SSE stream, metrics endpoint |

## 3. Architecture diagram

```mermaid
flowchart TB
    subgraph FE["React Frontend (separate repo)"]
        UI1[Incident Timeline]
        UI2[Hypothesis Board]
        UI3[Reconciliation Funnel]
        UI4[Approval Modal]
        UI5[Verification Before/After]
    end

    subgraph API["FastAPI Layer"]
        R1[REST: start / state / approve / trace]
        R2[SSE: live event stream]
        R3[Demo: reset / inject-failure]
    end

    subgraph AGENT["Agent Core (LangGraph)"]
        N1[1 Triage]
        N2[2 Gather Evidence]
        N3[3 RAG Retrieval]
        N4[4 Reconcile]
        N5[5 Hypotheses]
        N6[6 Validate Hypotheses]
        N7[7 Select Root Cause]
        N8[8 Classify Transactions]
        N9[9 Remediation Plan]
        N10{{10 HUMAN APPROVAL GATE}}
        N11[11 Execute Recovery]
        N12[12 Verify]
        N13[13 Preventive Recommendations]
        SC[Self-Correction Loop]
    end

    subgraph SVC["Domain Services"]
        S1[Hypothesis Engine]
        S2[Reconciliation and Eligibility Engine - deterministic]
        S3[Remediation Planner]
        S4[Idempotent Executor]
        S5[LLM Gateway: Gemini or Mock]
    end

    subgraph CONN["Dummy Connectors (interfaces)"]
        C1[Logs]
        C2[Deployments]
        C3[Payments]
        C4[Orders]
        C5[Event Bus]
        C6[Ticketing and Notification]
    end

    subgraph KB["RAG Knowledge Base - Chroma"]
        K1[Runbooks]
        K2[Past Incidents]
    end

    subgraph MEM["Memory"]
        M1[Short-term: graph state and checkpoints]
        M2[Long-term: resolved incidents, operator preferences]
    end

    subgraph OBS["Observability"]
        O1[Step traces: tool, input, output, latency, tokens]
        O2[Audit log: approvals and actions]
        O3[Metrics]
    end

    DB[(MySQL: users, synthetic data, idempotency store)]
    AUTH[Auth: register / login / JWT / RBAC]
    FE -- Bearer JWT --> AUTH
    AUTH --> API
    AUTH --> DB

    FE <--> API
    API --> AGENT
    N1 --> N2 --> N3 --> N4 --> N5 --> N6 --> N7 --> N8 --> N9 --> N10
    N6 -. all rejected / weak evidence .-> N2
    N10 -- approve --> N11 --> N12 --> N13
    N10 -- reject / edit --> N9
    N12 -- mismatch remains --> SC --> N11
    N11 -- failure --> SC

    AGENT --> SVC
    S5 --> AGENT
    SVC --> CONN
    CONN --> DB
    N3 --> KB
    AGENT <--> MEM
    AGENT --> OBS
    OBS --> R2
```

### Approval and execution sequence

```mermaid
sequenceDiagram
    participant U as Operator (React)
    participant A as FastAPI
    participant G as LangGraph Agent
    participant X as Idempotent Executor
    participant D as Dummy Systems
    U->>A: POST /incidents/start
    A->>G: run graph
    G-->>U: SSE: evidence, hypotheses, reconciliation
    G-->>U: SSE: remediation plan (graph paused)
    U->>A: POST /incidents/{id}/approve
    A->>G: resume with approval
    G->>X: execute plan (idempotency keys)
    X->>D: replay events / create orders / refund
    D-->>X: result or failure
    X-->>G: outcome (retry on failure with fix)
    G->>D: verify reconciliation again
    G-->>U: SSE: verification and preventive recommendations
```

## 4. Requirement coverage matrix

| # | Requirement | Module | Deliverable |
|---|---|---|---|
| 1 | Investigate logs and deployment history | M2, M3, Node 2 | Log and deployment connectors, correlation of error onset with 09:00 deploy |
| 2 | Retrieve runbooks and previous incidents | M4, Node 3 | Chroma RAG with citations |
| 3 | Reconcile payment, order and event records | M7, Node 4 | Three-way matching engine |
| 4 | Develop and validate root causes | M6, Nodes 5-7 | Hypothesis board with evidence for and against, confidence |
| 5 | Identify eligible transactions | M7, Node 8 | Buckets with reason codes |
| 6 | Remediation plan | M8, Node 9 | Plan with counts, money at risk, actions |
| 7 | Human approval | M8, Node 10 | Graph interrupt, approve / reject / edit |
| 8 | Execute approved recovery | M9, Node 11 | Idempotent batch executor |
| 9 | Verify outcome | Node 12 | Re-reconcile, before/after report |
| 10 | Preventive improvements | Node 13 | Recommendations backed by RAG and findings |
| A | Autonomous reasoning | M5, M6 | Agent chooses tools and next steps, loops when evidence is weak |
| B | RAG | M4 | Runbooks and past incidents, cited |
| C | Hypothesis validation | M6 | Each hypothesis tested by a tool query |
| D | Tool calling | M3 | Typed tool registry over the connectors |
| E | Memory | M11 | Short-term state, long-term learnings |
| F | Human-in-the-loop | M8 | Approval gate |
| G | Idempotency | M9 | Deterministic keys, re-run creates zero duplicates |
| H | Self-correction | M10 | Failure diagnosis, fix, retry, corrective verify pass |
| I | Observability | M12 | Trace, audit, SSE, metrics |
| J | Synthetic data and dummy connectors | M2, M3 | Seeded generator, mock connectors |

## 5. Modules in detail

### M0 Database, authentication and Swagger (built first)
- **MySQL and Workbench:** create schema `ecommerce_incident` and a dedicated app user. Connect Workbench to inspect tables. SQLAlchemy models with Alembic migrations, so the schema is versioned and reproducible. Connection settings come from `.env`.
- **Tables (auth):** `users` (id, email unique, full_name, password_hash, role, is_active, created_at).
- **Register:** validate email and password strength, hash with bcrypt, reject duplicates.
- **Login:** verify the password and issue one access JWT valid for 24 hours (claims: sub, role, exp). After expiry the user logs in again.
- **Protection:** a dependency reads the Bearer token and checks the role. 401 for invalid or expired tokens, 403 for the wrong role.
- **Swagger:** `/docs` with a `bearerAuth` security scheme (HTTP bearer, JWT), so the Authorize button works. Request and response examples, tags per module, and consistent error schema.
- **React TS side (separate app):** register and login pages, token storage, route guards, axios interceptor (redirect to login on 401).
- Done when: register, login, Authorize in Swagger and a protected `/auth/me` all work, and the tables are visible in Workbench.

### M1 Project foundation
- Folder layout:
```
Ecommerce_be/
  app/
    main.py
    config.py                 # env, LLM_PROVIDER
    api/                      # routes: auth, incidents, stream, demo, metrics
    auth/                     # security.py (JWT, bcrypt), deps.py (current user, roles)
    db/                       # session.py, models/, alembic/ migrations
    agent/
      graph.py                # LangGraph definition
      state.py                # IncidentState schema
      nodes/                  # one file per node
      tools.py                # tool registry
      prompts/
    llm/                      # gateway, gemini.py, mock.py
    services/                 # hypothesis, reconciliation, planner, executor
    connectors/               # base interfaces + dummy implementations
    rag/                      # ingest, retriever
    memory/                   # short_term, long_term
    observability/            # tracer, audit, metrics, event_bus
    data/
      generator.py            # seeded synthetic data
      seed/                   # runbooks/*.md, incidents/*.md
  tests/                      # unit, evaluation scenarios
  scripts/                    # seed, run_scenario
  .env.example
  requirements.txt
```
- Done when: the app starts, `/health` responds, and the config switch selects the LLM.

### M2 Synthetic data generator
- Fixed seed for repeatable numbers.
- Data sets:
  - Deployments: v2.13.x (stable) and v2.14.0 at 09:00, with a config diff.
  - Logs: about 5,000 lines across checkout, payment, order and event services. Normal before 09:15, then timeouts and schema validation errors on order-service.
  - Payments, orders and events, with about 120 "paid, no order" cases.
- Traps for the reasoning:
  - Orders created late (self-healed).
  - Payments already refunded.
  - Duplicate events.
  - Failed or pending payments (not affected).
  - A red-herring DB latency spike.
  - An unrelated pre-deploy failure.
- Done when: expected-answer files exist (true root cause, true recoverable set) for evaluation.

### M3 Dummy connectors and tool layer
- Each connector has an abstract interface and a dummy implementation over MySQL.
- Logs: `search_logs(service, from, to, level, query)`.
- Deployments: `list_deployments`, `get_diff`.
- Payments: `get_payments`, `refund_payment(idempotency_key)`.
- Orders: `get_orders`, `create_order(idempotency_key)`.
- Event bus: `get_events`, `replay_event(idempotency_key)`.
- Ticketing and notification: `create_incident_report`, `notify_customers`.
- Tool registry gives the agent typed descriptions and validation. Every call is traced.

### M4 RAG knowledge base
- Content:
  - Runbooks: payment-order mismatch, replay vs refund decision, rollback procedure, customer comms.
  - 5-6 past incidents: one close match, one misleading, others for preventive ideas.
- Ingest: chunking, metadata (type, service, date), Chroma collection.
- Retrieval: top-k with a relevance threshold. Citations (source and section) are attached to every plan and recommendation.
- The agent shows what it retrieved and what it ignored.

### M5 Agent core (LangGraph)
- State: incident id, timeline, evidence, retrieved docs, hypotheses, selected root cause, buckets, plan, approval status, execution results, verification, retries.
- Nodes as in the diagram. Conditional edges:
  - Weak evidence loops back to gathering.
  - Reject or edit loops back to planning.
  - Failure or remaining mismatch loops to self-correction.
- Checkpointer stores state so the graph can pause at approval and resume.
- LLM drives reasoning and tool choice. Mock mode follows scripted decisions so the demo is deterministic.

### M6 Hypothesis engine
- Generates 4-5 candidates:
  1. Bad deploy v2.14.0 (event schema change).
  2. DB latency spike.
  3. Payment gateway issue.
  4. Retry/timeout bug.
  5. Event bus outage.
- Each has a test (a tool query), evidence for and against, and a confidence score.
- Rejected hypotheses are shown with the reason.
- Selection requires a confidence threshold, otherwise it gathers more evidence.

### M7 Reconciliation and eligibility engine
- Deterministic code (not LLM) so money logic is trustworthy.
- Three-way join: payment, order, event.
- Buckets, each with a reason code:
  - **Recover by replay**: payment captured, event exists but not consumed, order missing.
  - **Recover by refund**: payment captured, event missing or order not creatable (for example expired stock).
  - **Already healed**: order exists late.
  - **Already refunded**.
  - **Manual review**: ambiguous cases, duplicates.
  - **Not affected**: failed or pending payments, pre-deploy.
- Outputs counts and total amount per bucket.

### M8 Remediation planner and human-in-the-loop
- Plan contents: root cause, buckets with counts and amount, action per bucket, risks, blast-radius limits, rollback and dry-run result, cited runbook steps.
- Graph pauses at the approval gate.
- API: approve, reject (with reason), edit (for example exclude a bucket or a transaction, change batch size).
- Reject or edit returns to planning. All decisions go to the audit log with the actor and time.

### M9 Idempotent executor
- Key per action: `hash(txn_id + action + plan_version)`, stored in an idempotency table.
- Batching, rate limits, dry-run mode, partial-failure tracking.
- Demo proof: re-running the approved plan creates zero duplicate orders or refunds.

### M10 Self-correction
- Injectable failure (`/demo/inject-failure`), for example replay rejected by schema validation.
- Agent reads the error, retrieves the relevant runbook or past incident, adjusts (for example a payload transform), retries a small canary, then continues the batch.
- Verification finds any remaining mismatch and triggers a corrective pass, with a retry cap and escalation to a human.

### M11 Memory
- Short-term: LangGraph state and checkpoints per incident.
- Long-term: resolved incident summaries, what fixed them, and operator preferences (for example "always refund above X").
- Recalled at triage in the next run, and shown in the UI as "memory used".

### M12 Observability
- Every node and tool call produces a span: name, inputs, outputs, latency, tokens, status.
- Live SSE event stream for the React timeline.
- Audit log: approvals, executions, idempotency hits.
- Metrics endpoint: run duration, tool calls, retries, recovered count and amount.

### M13 API contract (for the React app)
All routes except register, login and health require `Authorization: Bearer <JWT>`.

| Method | Path | Purpose | Role |
|---|---|---|---|
| POST | `/auth/register` | Create user | public |
| POST | `/auth/login` | Returns a 24-hour access token | public |
| POST | `/auth/logout` | Invalidates the current token immediately (stored in `revoked_tokens` by `jti`) | any |
| GET | `/auth/users` | List users | ADMIN |
| PATCH | `/auth/users/{id}/role` | Change a user's role (cannot change own role) | ADMIN |
| GET | `/deployments` | List releases, newest first (filters: service, from, to) | any |
| POST | `/deployments` | Record a release (mimics a CI/CD webhook); optional structured `diff` | ADMIN |
| GET | `/deployments/{id}/diff` | What one release changed: files, config values, event schemas, previous version | any |
| GET | `/logs` | Search logs, oldest first, paged (filters: service, level, from, to, q, payment_id, limit, offset) | any |
| GET | `/payments` | Search payment gateway records in INR, oldest first, paged, with `total_amount` over all matches (filters: status, from, to, payment_id, cart_id, limit, offset) | any |
| GET | `/orders` | Search order service records, oldest first, paged, with `total_amount` over all matches (filters: order_id, payment_id, payment_ids (comma-separated, max 200), cart_id, source, from, to, limit, offset) | any |
| GET | `/events` | Search event bus messages, oldest first, paged, with `status_counts` over all matches (filters: event_id, payment_id, payment_ids (comma-separated, max 200), cart_id, status, from, to, limit, offset) | any |
| POST | `/demo/reset` | Wipe and rebuild the synthetic data in one transaction (body `{"confirm": true}`); users are kept; 409 if already running | ADMIN |
| GET | `/summary` | Dashboard of symptoms only: totals, payments by status, latest release, errors since it, and a 15-minute chart (07:00-12:00) of payments vs orders vs parked events | any |
| GET | `/tools` | List the tools the agent can call, with descriptions and input schemas | any |
| POST | `/tools/call` | Run a tool by name with arguments; validates input, explains errors in plain language, logs every call | OPERATOR, ADMIN |
| GET | `/tool-calls` | History of tool calls, newest first (filters: tool, status, limit, offset) | any |
| GET | `/idempotency-keys` | Completed write actions, newest first (filters: action, target, limit, offset) | any |
| GET | `/incident-reports` | List incident tickets, newest first (filters: status, severity, limit, offset) | any |
| GET | `/incident-reports/{ref}` | One ticket with its full timeline | any |
| GET | `/notifications` | The customer message outbox, newest first (filters: payment_id, template, incident_ref, customer_email, limit, offset); nothing is really sent | any |
| GET | `/knowledge/search` | Search runbooks and past incidents by meaning (Chroma, local embeddings); cited chunks with relevance score (query, doc_type, top_k) | any |
| GET | `/knowledge/documents` | Every document in the library with chunk counts | any |
| POST | `/incidents/start` | Start an agent investigation (returns 202 with RUN-xxxx; works in the background) | OPERATOR, ADMIN |
| GET | `/incidents` | All runs, newest first (filter: status) | any |
| GET | `/incidents/{run_id}` | Run status, current step and the notebook (state) so far | any |
| GET | `/incidents/{run_id}/events` | The run's timeline, oldest first; poll with `?after=<id>` | any |
| GET | `/incidents/{run_id}/hypotheses` | Five hypotheses with evidence for and against, confidence, verdict, the chosen root cause and the past-incident assessment | any |
| GET | `/incidents/{run_id}/plan` | The remediation plan awaiting approval: totals, steps and batches, what is left alone, risks with citations, canary dry runs, content hash; the run is `WAITING_APPROVAL` and nothing has changed | any |
| POST | `/incidents/{run_id}/approve` | Approve the pending plan (body: `plan_hash`, `comment`); the hash must match; the starter cannot approve unless ADMIN or `ALLOW_SELF_APPROVAL=true`; run becomes `APPROVED` | OPERATOR, ADMIN |
| POST | `/incidents/{run_id}/reject` | Reject with a reason; the run ends and nothing is changed | OPERATOR, ADMIN |
| POST | `/incidents/{run_id}/edit` | Exclude payments or a bucket or use smaller batches; the agent re-plans a new version that needs a fresh approval | OPERATOR, ADMIN |
| GET | `/incidents/{run_id}/approvals` | Every decision, newest first (who, when, plan version and hash) | any |
| POST | `/incidents/{run_id}/execute` | Execute the approved plan in the background (also resumes a `STOPPED` run); only listed actions are allowed; canary, dry run and verification per batch | OPERATOR, ADMIN |
| GET | `/incidents/{run_id}/execution` | Progress per step and batch, outcomes, the final reconciliation check | any |
| POST | `/demo/inject-failure` | Arm a one-time fault (the Nth real replay is rejected) for the self-correction demo; `DELETE` or a reset disarms it | ADMIN |
| POST | `/incidents/{run_id}/finalize` | Build the final report, resolve the ticket, save a lesson to memory; idempotent; only an executed run whose final reconciliation matched | OPERATOR, ADMIN |
| GET | `/incidents/{run_id}/report` | The final report: headline, before and after, story and agent timelines, safety record, approvals, cited recommendations | any |
| GET | `/memory/lessons` | What the agent has learned from finished incidents (kept across data resets unless `clear_memory` is set on reset) | any |
| GET | `/memory/recall` | What the agent would recall for a description of the situation: similar lessons with a 0 to 1 score (threshold 0.35); read-only | any |
| GET | `/incidents/{run_id}/stream` | Live timeline of one run as Server-Sent Events: replays what exists, then pushes new events; resume with `?after=` or `Last-Event-ID`; `follow=false` replays and closes; closes itself on COMPLETED or FAILED, or sends `timeout` after 10 quiet minutes | any |
| GET | `/stream` | Live feed of every run's events, starting from now unless `after` is given | any |
| GET | `/metrics` | Runs by status, timings, tool calls by tool, self-corrections, approvals, money recovered, lessons | any |
| GET | `/metrics/prometheus` | The same numbers in the Prometheus text format | any |
| GET | `/evaluation/answer-key` | What a correct investigation must find (counts, money, root cause), from the data generator | any |
| GET | `/evaluation/run` | Checks a run against the answer key and the safety rules; read-only; PASS, FAIL or SKIP per check | ADMIN |

Demo tools (run against the live API): `python -m scripts.run_demo [--inject-failure] [--scenario full|edit|reject] [--fresh-memory] [--pause] [--no-live]` plays the whole incident and ends with the scoreboard; `python -m scripts.evaluate [--run RUN-0001]` prints the scoreboard and exits non-zero if a check failed.

React (fetch-based reader, because `EventSource` cannot send the JWT header):

```ts
export async function watchRun(runId: string, token: string, onEvent: (type: string, data: any) => void, signal: AbortSignal) {
  let lastId = "";
  for (;;) {                                   // reconnect, resuming where it stopped
    const res = await fetch(`${API}/incidents/${runId}/stream`, {
      headers: { Authorization: `Bearer ${token}`, ...(lastId && { "Last-Event-ID": lastId }) }, signal });
    const reader = res.body!.pipeThrough(new TextDecoderStream()).getReader();
    let buffer = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += value;
      for (const block of buffer.split("\n\n").slice(0, -1)) {
        const msg: any = {};
        for (const line of block.split("\n")) {
          if (line.startsWith(":")) continue;  // keep-alive
          const i = line.indexOf(": "); msg[line.slice(0, i)] = line.slice(i + 2);
        }
        if (msg.id) lastId = msg.id;
        if (msg.event) onEvent(msg.event, JSON.parse(msg.data));
        if (msg.event === "run_state" && ["COMPLETED", "FAILED"].includes(JSON.parse(msg.data).status)) {/* last events follow, then it closes */}
      }
      buffer = buffer.slice(buffer.lastIndexOf("\n\n") + 2);
    }
    if (signal.aborted || /* run finished */ false) return;
    await new Promise(r => setTimeout(r, 1000));
  }
}
```

Recall (step 24): after triage the agent calls the read tool `search_memory`. A strong match becomes a **lead**: that cause is tested first and labelled "recalled from LSN-xxxx". Memory never skips a check, changes a score or shapes the plan; the report's `memory` section says whether the recalled cause was confirmed or wrong this time.
| GET | `/incidents/{run_id}/reconciliation` | Every payment in the incident window in exactly one bucket (REPLAY, REFUND, ALREADY_HEALED, ALREADY_REFUNDED, HEALTHY, NOT_AFFECTED, MANUAL_REVIEW) with a reason code; summary, money per bucket and a paged list (filters: bucket, limit, offset) | any |

`/tool-calls` also accepts `run_id`. While a run is active, write tools are blocked in code until a plan is approved.

Write tools (run through `POST /tools/call`, operator or admin, all dry-run by default and idempotent per payment): `replay_event` (creates the missing order from a parked event) and `refund_payment` (refunds the full amount when replay is impossible). The two lock each other out: a refunded payment cannot be replayed, and a payment with an order cannot be refunded.
| GET | `/auth/me` | Current user | any |
| GET | `/health` | Liveness | public |

Incident routes (the Role column applies to the auth table above; for these: VIEWER reads, OPERATOR starts and approves, ADMIN also uses `/demo/*`):

| Method | Path | Purpose |
|---|---|---|
| POST | `/incidents/start` | Start the investigation |
| GET | `/incidents/{id}/stream` | SSE live events |
| GET | `/incidents/{id}/state` | Current state snapshot |
| POST | `/incidents/{id}/approve` | Approve the plan |
| POST | `/incidents/{id}/reject` | Reject with reason |
| POST | `/incidents/{id}/edit` | Edit the plan then re-plan |
| GET | `/incidents/{id}/trace` | Full trace |
| GET | `/incidents/{id}/report` | Final report |
| GET | `/metrics` | Metrics |
| POST | `/demo/reset` | Reseed the data |
| POST | `/demo/inject-failure` | Trigger self-correction demo |
| POST | `/demo/rerun-execution` | Prove idempotency |

SSE event types: `step_started`, `tool_call`, `rag_retrieved`, `hypothesis_updated`, `plan_ready`, `awaiting_approval`, `execution_progress`, `self_correction`, `verification`, `completed`.

### M14 Evaluation and demo polish
- Tests assert: correct root cause, exact recoverable set, no wrong refunds, zero duplicates on re-run, self-correction succeeds, approval cannot be bypassed.
- One-command scenario runner.
- 10-minute demo script mapping each step to the 10 requirements and the capabilities above.

## 6. Build order and milestones
| Phase | Modules | Milestone |
|---|---|---|
| 0 | M0 (below) | MySQL schema, register/login, JWT, Swagger Authorize working |
| 1 | M1, M2, M3 | Data and connectors queryable |
| 2 | M4, M7 | RAG works, reconciliation correct against expected answers |
| 3 | M5, M6 | Agent reaches the root cause autonomously |
| 4 | M8, M9 | Approval gate, then idempotent recovery |
| 5 | M10, M11 | Self-correction and memory |
| 6 | M12, M13 | Streaming, trace and API ready for the frontend |
| 7 | M14 | Evaluation suite and demo script |

## 7. Key design principles
- LLM reasons and plans. Deterministic code decides money movement.
- Nothing mutates without approval, and every mutation is idempotent.
- Every claim carries evidence or a citation.
- Mock mode makes the demo reproducible without any API key.

## 8. Final decisions (POC)
| Decision | Choice |
|---|---|
| LLM | Pluggable: Mock by default, Gemini optional (free key) with fallback to Mock |
| Embeddings | Local sentence-transformer (`all-MiniLM-L6-v2`), no key |
| Vector store | Chroma, local, persisted to disk |
| Orchestration | LangGraph |
| Database | MySQL 8 with Workbench |
| Auth | JWT access token valid 24 hours (no refresh token), bcrypt, roles |
| React token storage | `localStorage` for the POC (httpOnly cookie for production) |
| SSE with JWT | Fetch-based stream client in React |
| Approvals | Recorded under the authenticated user |
- Token lifetime: 24 hours, set by `ACCESS_TOKEN_MINUTES=1440`.
- SSE with JWT: browsers' EventSource cannot send headers, so the React app will use a fetch-based SSE client (or a short-lived stream token).
- Approval is recorded under the authenticated user, so the audit log shows who approved.
