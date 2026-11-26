# Support Agent MVP Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a demo-ready support-agent MVP with a customer chat, manager workspace, product/knowledge search, a custom tool-using agent via OpenRouter, escalation, and manager-reviewed quote drafts.

**Architecture:** Keep the existing FastAPI + PostgreSQL monolith and embedded Jinja/vanilla-JS UI. The application owns state, retrieval, PII masking, tools, calculations, and permissions; OpenRouter supplies only model completions and tool-call proposals.

**Tech Stack:** Python 3.11+, FastAPI, SQLAlchemy, PostgreSQL 15+, HTTPX, Pydantic, Jinja2, vanilla JS, PyYAML, Python standard library. Reuse existing dependencies; no OpenCode agent/SDK.

**Spec:** `docs/superpowers/specs/2026-11-26-support-agent-design.md`

## Global Constraints

- The target is a working hackathon demo, not production readiness, high availability, or a production security certification.
- The brief estimates 500 requests/day and a 200,000-item catalog; product retrieval must use database indexes, not load the catalog into application memory per request.
- Use the Softline product feed, relevant documentation/delivery pages, and the 495 supplied masked support dialogues.
- OpenRouter is an external model API. Send only masked conversation context and the minimum public product/knowledge excerpts; do not send original PII, credentials, or customer-uploaded documents.
- The agent is application code with a bounded tool loop. The model cannot query the database, browse arbitrary URLs, send email, or issue invoices.
- Product facts and quote arithmetic must come from persisted source data and deterministic application code; missing facts are stated as unknown or escalated.
- A quote is a draft only, requires explicit customer confirmation of item and quantity, and must be checked by a manager before it is shared.
- Build and validate the client and manager paths in Russian. Do not claim all possible support scenarios are covered.
- No production deployment or third-party integrations beyond OpenRouter are required for the demo.

## Review Focus

1. **The feed is unavailable, malformed, or partially changed** → retain the last successful catalog and report the import failure; test in Task 3.
2. **A later turn contains PII from an earlier message or example** → the complete outbound LLM payload remains masked; test in Tasks 2 and 6.
3. **A tool call has invalid arguments, unknown IDs, or asks for an unsupported action** → reject it without executing it or exposing internal errors; test in Task 7.
4. **A manager takes over while the agent is processing** → do not post a later automatic answer after takeover; test in Task 9.
5. **Quote data has missing prices/terms or decimal amounts** → do not invent values; calculate exact totals and require manager review; test in Task 5.

---

## File Structure

| File | Responsibility |
|---|---|
| `app/config.py` | Environment configuration, `.env` loading, OpenRouter and manager settings |
| `app/db.py` | SQLAlchemy engine, session factory, `get_db` dependency |
| `app/models.py` | Conversation, Message, Product, KbChunk, QuoteDraft, QuoteItem, LlmUsage |
| `app/schemas.py` | Request/response and tool argument Pydantic schemas |
| `app/pii.py` | Local PII masking and safe-payload preparation |
| `app/ingest/catalog.py` | Download, parse, validate, and atomically import the product feed |
| `app/ingest/knowledge.py` | Import allowlisted documentation and delivery pages into searchable chunks |
| `app/ingest/examples.py` | Import the provided masked dialogue files |
| `app/ingest/__main__.py` | Explicit CLI entry point for data imports |
| `app/search.py` | Indexed PostgreSQL product and knowledge retrieval |
| `app/quotes.py` | Quote draft creation, exact calculations, HTML preview |
| `app/llm.py` | OpenRouter HTTP client and normalized completion result |
| `app/agent/tools.py` | Validated application tool definitions and execution |
| `app/agent/orchestrator.py` | Bounded tool loop, conversation state, final answer/escalation |
| `app/routes.py` | Customer chat, manager API, and page routes |
| `app/templates/chat.html` | Customer chat page |
| `app/templates/manager.html` | Manager queue and conversation page |
| `app/static/style.css` | Shared page styles |
| `app/static/app.js` | Customer chat interactions |
| `app/static/manager.js` | Manager queue, takeover, and reply interactions |
| `tests/` | Unit and PostgreSQL-backed integration tests for the MVP flows |
| `README.md` | Local setup, import, startup, demo cases, and limitations |
| `.env.example` | Required local configuration names and safe placeholders |

## Tasks

### Task 1: Database models and runtime configuration

**Files:**
- Create: `app/config.py`, `app/schemas.py`
- Modify: `app/db.py`, `app/models.py`, `app/main.py`, `run_server.py`, `.env.example`
- Test: `tests/test_models.py`

**Interfaces:**
- Consumes: `DATABASE_URL`, `SECRET_KEY`, `MANAGER_PASSWORD`, OpenRouter settings from environment.
- Produces: `get_db()`, `Settings`, SQLAlchemy models `Conversation`, `Message`, `Product`, `KbChunk`, `QuoteDraft`, `QuoteItem`, `LlmUsage`.

- [ ] **Step 1: Write model tests** for conversation status/JSON state, message roles and relationships, product source fields, quote items, and LLM usage.
- [ ] **Step 2: Run `pytest tests/test_models.py -q`** and confirm the tests fail before implementation.
- [ ] **Step 3: Implement config, models, and `get_db()`**; load `.env` for local runs, use `DATABASE_URL` rather than the hard-coded URL, and keep table creation in the existing FastAPI lifespan.
- [ ] **Step 4: Remove the developer-specific `chdir`** from `run_server.py`; both launchers must work from the project root without an absolute user path.
- [ ] **Step 5: Run `pytest tests/test_models.py -q`** and verify all model tests pass against SQLite.

### Task 2: PII masking for all model-bound context

**Files:**
- Create: `app/pii.py`
- Test: `tests/test_pii.py`

**Interfaces:**
- Consumes: current text, prior conversation messages, and dialogue examples.
- Produces: `mask_pii(text: str) -> str` and `prepare_llm_texts(texts: list[str]) -> list[str]`.

- [ ] **Step 1: Write failing tests** for masking email, Russian phone, INN/KPP, labeled full name, company legal names, labeled address, password/API key, and PII in a previous turn; assert product name, quantity, and licensing terms remain.
- [ ] **Step 2: Run `pytest tests/test_pii.py -q`** and verify failure before implementation.
- [ ] **Step 3: Implement local rules using the standard library**; apply them to every message/example assembled for the model, not just the latest user text.
- [ ] **Step 4: Add an outbound-payload test helper** that rejects detected unmasked email, phone, INN/KPP, and secret patterns before transport.
- [ ] **Step 5: Run `pytest tests/test_pii.py -q`** and verify all cases pass. Do not describe heuristic name/address detection as complete anonymization.

### Task 3: Catalog, knowledge, and dialogue import

**Files:**
- Create: `app/ingest/__init__.py`, `app/ingest/catalog.py`, `app/ingest/knowledge.py`, `app/ingest/examples.py`, `app/ingest/__main__.py`
- Modify: `app/models.py` only if source fields require a directly related adjustment
- Test: `tests/test_catalog_import.py`, `tests/test_knowledge_import.py`

**Interfaces:**
- Consumes: `FEED_URL`, allowlisted `KB_URLS`, `DIALOG_EXAMPLES_DIR`, and a SQLAlchemy session.
- Produces: `import_catalog(session, source) -> ImportResult`, `import_knowledge(session, urls) -> ImportResult`, `import_examples(session, directory) -> int`.

- [ ] **Step 1: Add a small feed fixture** based on the actual downloaded feed format with valid, missing-optional-field, and malformed records.
- [ ] **Step 2: Write failing tests** for field mapping, stable-key upsert, repeat-import idempotency, invalid-feed rejection, and retaining old products after failed import.
- [ ] **Step 3: Implement gzip/feed parsing** using the observed feed format; stage and validate rows before replacing/upserting the active catalog, in bounded batches.
- [ ] **Step 4: Write failing tests** for allowlisted HTML page extraction, chunk metadata/URL retention, HTTP failure, and masked dialogue import.
- [ ] **Step 5: Implement import of selected documentation/delivery URLs** with `html.parser`; persist title, source URL, import time, and searchable text. Import only already-masked example files and preserve their categories.
- [ ] **Step 6: Implement `python -m app.ingest`** with explicit catalog, knowledge, and examples commands; imports must not run on normal web-app startup.
- [ ] **Step 7: Run `pytest tests/test_catalog_import.py tests/test_knowledge_import.py -q`** and verify successful and failure-path tests pass.

### Task 4: Indexed product and knowledge search

**Files:**
- Create: `app/search.py`
- Test: `tests/test_search_postgres.py`

**Interfaces:**
- Consumes: SQLAlchemy session, product query/filter or knowledge query.
- Produces: `search_products(session, query, filters, limit=5) -> list[Product]`, `search_knowledge(session, query, limit=5) -> list[KbChunk]`, `compare_products(session, product_ids) -> list[dict]`.

- [ ] **Step 1: Write PostgreSQL-backed tests** for exact SKU first, Russian title/vendor search, typo or alternate product-name search, filters, result limit, knowledge search, and empty/no-match queries.
- [ ] **Step 2: Run the tests against `TEST_DATABASE_URL`** and verify the tests fail before implementation.
- [ ] **Step 3: Implement exact identifier lookup followed by indexed Russian full-text search**; add PostgreSQL trigram fallback for product names and GIN indexes for indexed search fields.
- [ ] **Step 4: Implement structured filters and comparison** using only available product fields; represent missing price/availability/delivery data as unknown.
- [ ] **Step 5: Run `pytest tests/test_search_postgres.py -q`** against PostgreSQL and verify all retrieval cases pass on a fixture with representative Russian product data.

### Task 5: Quote draft service

**Files:**
- Create: `app/quotes.py`
- Test: `tests/test_quotes.py`

**Interfaces:**
- Consumes: confirmed product IDs and quantities, locally held buyer fields, SQLAlchemy session.
- Produces: `create_quote_draft(session, product_quantities, buyer_fields) -> QuoteDraft`; quote preview HTML rendered from persisted data.

- [ ] **Step 1: Write failing tests** for requiring confirmed product and quantity, missing price/terms placeholders, line total and grand total using `Decimal`, and manager-review status.
- [ ] **Step 2: Run `pytest tests/test_quotes.py -q`** and verify failure before implementation.
- [ ] **Step 3: Implement draft generation** from verified catalog fields and the supplied Softline template layout; do not use LLM output for names, prices, taxes, dates, terms, or arithmetic.
- [ ] **Step 4: Render an HTML preview suitable for browser printing**; mark unknown buyer details, VAT, payment, delivery, and validity as requiring manager input.
- [ ] **Step 5: Run `pytest tests/test_quotes.py -q`** and verify arithmetic and missing-data tests pass.

### Task 6: OpenRouter model client

**Files:**
- Create: `app/llm.py`
- Modify: `app/config.py`, `.env.example`, `requirements.txt` only if a missing dependency is proven necessary
- Test: `tests/test_llm.py`

**Interfaces:**
- Consumes: `OPENROUTER_API_KEY`, `OPENROUTER_MODEL`, messages, and tool schemas.
- Produces: `OpenRouterClient.complete(messages, tools) -> CompletionResult` with content, tool calls, model, input/output token usage.

- [ ] **Step 1: Write tests with a mocked HTTP transport** for valid text response, tool-call response, usage extraction, timeout, non-success HTTP response, and malformed JSON.
- [ ] **Step 2: Run `pytest tests/test_llm.py -q`** and verify failure before implementation.
- [ ] **Step 3: Implement an async HTTPX client** for OpenRouter's chat-completions API; keep API keys server-side, set connect/read timeouts, parse errors explicitly, and do not silently return a success-shaped fallback.
- [ ] **Step 4: Reject incomplete tool calls and enforce the safe-payload check** before sending any request.
- [ ] **Step 5: Run `pytest tests/test_llm.py -q`** and verify mocked transport tests pass without network credentials.

### Task 7: Agent tools and bounded orchestration

**Files:**
- Create: `app/agent/__init__.py`, `app/agent/tools.py`, `app/agent/orchestrator.py`
- Test: `tests/test_agent.py`

**Interfaces:**
- Consumes: a persisted conversation, current client message, search/quote services, `OpenRouterClient`.
- Produces: `run_turn(session, conversation_id, text) -> AgentTurnResult` containing final text, citations, quote draft ID if created, status, and usage.
- Allowed tools: `search_products`, `get_product`, `compare_products`, `search_knowledge`, `create_quote_draft`, `escalate`.

- [ ] **Step 1: Write failing mocked-agent tests** for multi-step product search, asking a follow-up when required product fields are missing, citing source URLs, no unsupported availability claims, quote confirmation, and requested human handoff.
- [ ] **Step 2: Add tests** for invalid tool name/arguments, unknown product IDs, tool failure, maximum five tool calls per turn, PII masking across full history, and manager-assigned conversations never calling the model.
- [ ] **Step 3: Implement Pydantic-validated tool arguments** and application-only tool execution; never execute arbitrary model-provided SQL, URLs, code, or filesystem operations.
- [ ] **Step 4: Implement the five-call bounded loop** with persisted conversation requirements/state, messages, tool results, citations, and `LlmUsage`. Stop and return a clear outcome at the call limit or provider failure.
- [ ] **Step 5: Implement explicit quote confirmation** before calling `create_quote_draft`; the agent may request confirmation but cannot mark a quote manager-approved.
- [ ] **Step 6: Run `pytest tests/test_agent.py -q`** and verify all mocked tool-loop and safety tests pass.

### Task 8: Customer chat API and page

**Files:**
- Create: `app/templates/chat.html`, `app/static/app.js`, `app/static/style.css`
- Modify: `app/routes.py`, `app/main.py`
- Test: `tests/test_chat_routes.py`

**Interfaces:**
- Consumes: customer text and an opaque conversation session token.
- Produces: `GET /chat`, `POST /api/chat`, and `GET /api/conversations/{id}/messages` for the owning session only.

- [ ] **Step 1: Write API tests** for conversation creation, multi-turn history, validation of empty/oversized messages, session isolation, and agent response rendering.
- [ ] **Step 2: Implement the chat endpoints**; use an unpredictable session token in an HttpOnly cookie and verify ownership before reading or appending messages.
- [ ] **Step 3: Create the chat template and vanilla-JS client** with message history, loading state, product/source links, escalation status, and safe text rendering.
- [ ] **Step 4: Connect routes and static assets** in the existing FastAPI app without removing `/health`.
- [ ] **Step 5: Run `pytest tests/test_chat_routes.py -q`** and verify all route tests pass.

### Task 9: Manager workspace and takeover

**Files:**
- Create: `app/templates/manager.html`, `app/static/manager.js`
- Modify: `app/routes.py`, `app/models.py` only if manager assignment metadata is required
- Test: `tests/test_manager_routes.py`

**Interfaces:**
- Consumes: `MANAGER_PASSWORD`, manager actions, conversation ID.
- Produces: `GET /manager`, `GET /api/manager/conversations`, `GET /api/manager/conversations/{id}`, `POST /api/manager/conversations/{id}/takeover`, `POST /api/manager/conversations/{id}/messages`, `POST /api/manager/conversations/{id}/close`.

- [ ] **Step 1: Write tests** for manager authentication, queue ordering/status, complete role-labeled history, takeover, manager reply, close, and quote review.
- [ ] **Step 2: Add a race-oriented test** where takeover occurs during a mocked LLM call; the late agent response must not be persisted or shown after takeover.
- [ ] **Step 3: Implement manager endpoints** with HTTP Basic authentication using the configured demo password; re-check conversation status before committing an agent reply.
- [ ] **Step 4: Create the manager page** with queue, transcript, citations, takeover/close actions, reply form, and printable quote preview.
- [ ] **Step 5: Run `pytest tests/test_manager_routes.py -q`** and verify all access and takeover tests pass.

### Task 10: End-to-end demo, cost display, and README

**Files:**
- Create: `tests/test_e2e.py`, `README.md`
- Modify: `app/templates/chat.html`, `app/templates/manager.html`, `.env.example` if required by the runnable setup

**Interfaces:**
- Consumes: running FastAPI app, PostgreSQL, imported catalog/knowledge/examples, configured OpenRouter model.
- Produces: reproducible demo flow, persisted token and model cost per request, documented startup/import steps.

- [ ] **Step 1: Write a mock-provider E2E test** covering chat → tool search → answer with source → manager takeover → manager reply → no subsequent agent reply.
- [ ] **Step 2: Add a quote E2E test** covering explicit customer confirmation, draft preview, deterministic totals, and manager review.
- [ ] **Step 3: Implement cost reporting** from actual usage and the selected model's configured input/output rates; label infrastructure cost as an estimate and document its assumptions.
- [ ] **Step 4: Write README instructions** for PostgreSQL, environment setup, explicit feed/knowledge/example imports, app startup, manager access, demo scenarios, and OpenRouter data/privacy limitations.
- [ ] **Step 5: Run focused unit tests and the E2E suite**; manually verify both pages and the full demo flow in a browser with mock LLM responses.
- [ ] **Step 6: Run one live OpenRouter smoke test only after configuration is supplied**; verify the outgoing payload is masked and token usage is recorded.

## Execution Order and Parallel Work

The tasks have these real dependencies; numbering alone does not imply a dependency:

```text
Task 1
├── Task 2 ───────────────────────────┐
├── Task 3 ──┬── Task 4 ──────────────┤
│            └── Task 5 ──────────────┤
└── Task 6 ───────────────────────────┴── Task 7 ── Task 8 ── Task 9 ── Task 10
```

- Finish Task 1 before parallel implementation begins; it establishes the shared schema and settings.
- After Task 1, Tasks 2, 3, and 6 can run in parallel. They own separate files; Task 3 must not edit configuration or OpenRouter files.
- After Task 3, Tasks 4 and 5 can run in parallel. They use the stable models but own separate search and quote modules.
- Task 7 starts only after Tasks 2, 4, 5, and 6 pass their tests; it integrates their public interfaces.
- Tasks 8 and 9 are sequential and should stay with one implementer because both add routes and UI behavior to the same application flow. Task 9 must add the manager paths without changing the customer API contract.
- Task 10 is the final integration gate and starts only after Tasks 1–9 are complete.

For subagent-driven execution, assign only the independent groups above to parallel agents. Give each agent its task section, the spec, exact owned files, and a stop condition of passing its focused tests; the coordinating implementer owns shared-file integration, Task 7, and Task 10. Do not let agents edit overlapping files concurrently.

## Self-review against spec

1. **Coverage:** Tasks 1–10 cover storage, 200k catalog import/search, docs and examples, PII masking, custom multi-step agent, OpenRouter, both interfaces, manager takeover, quote draft, and token/cost reporting. No task claims full coverage of all possible questions.
2. **Failure paths:** Feed replacement, missing facts, tool validation, provider failures, session isolation, takeover race, quote arithmetic, and PII in history all have named tests.
3. **Interfaces:** Search, quote, LLM, and agent signatures are defined before their API/manager consumers. Agent tool names match the spec and tests.
4. **MVP boundary:** No OpenCode SDK, production deployment, asynchronous job infrastructure, automatic email/invoice, or unapproved third-party system is introduced.
5. **Existing project:** The plan extends the current FastAPI/SQLAlchemy skeleton, fixes the hard-coded launcher path, and reuses the current dependencies where possible.

---

**Plan complete. Review the tasks and confirm that the plan is finished before implementation begins. If approved, use subagent-driven execution for the independent groups above, then integrate and verify the full demo.**
