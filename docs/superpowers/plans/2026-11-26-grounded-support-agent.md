# Grounded Support Agent Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ground customer answers in the current Softline catalog and approved public documentation, with verifiable citations, safe manager-reviewed actions, and a protected pilot path.

**Architecture:** Keep product facts in the existing relational database and ingest the compressed Yandex YML feed plus bounded, allowlisted documentation pages. Use database full-text retrieval to return typed evidence to a bounded tool loop; persist citations and server-verified quote intent. Keep the local demo passwordless, while pilot mode fails closed unless configurable OIDC access is set up.

**Tech Stack:** Python, FastAPI, SQLAlchemy, SQLite FTS5, PostgreSQL full-text search, Pydantic, httpx, pytest, OpenRouter.

**Spec:** `docs/superpowers/specs/2026-11-26-grounded-support-agent-design.md`

## Global Constraints

- Keep the existing FastAPI, SQLAlchemy, SQLite/PostgreSQL support, and OpenRouter integration; do not add a service dependency without measured need.
- `FEED_URL` is the canonical product source. Configure `https://store.softline.ru/feeds/Softline.yml.gz`.
- Crawl only public HTML pages under `https://docs.softline.com/ru-ru/` and `https://store.softline.ru/delivery_info/`; do not follow links to account, payment, or merchant actions that require credentials or perform side effects.
- Configure and run crawling/import explicitly or on a schedule; do not fetch external sources on application startup or on each customer request.
- Preserve PII masking before sending conversation text to the model.
- Map the feed's offer `available` attribute only as source-provided availability, not quantity on hand.
- Existing `create_all()` startup does not migrate existing tables. Avoid unnecessary schema changes; if a new indexed/typed field is required, provide an explicit SQLite/PostgreSQL-compatible migration.
- Preserve passwordless local demonstration while protecting manager and operational endpoints in the private pilot. Do not hard-code credentials.
- The private-pilot identity provider is not selected yet. Keep the integration configurable, and do not mark the pilot deployable until OIDC/SSO or protected reverse-proxy access is configured and verified.
- NetAngels is a likely host, not a confirmed final platform. Keep the app portable and make host-specific cost claims only after the plan and expected request volume are known.

## Review Focus

- Malformed or truncated gzip/XML must not replace the last good catalog; test this in Task 2.
- Redirects or discovered links outside the approved host/path scope must not be fetched, and failed pages must retain prior chunks; test this in Task 3.
- Dialogue examples and inactive catalog rows must not be presented as current products; source-provided unavailability may be stated only as unavailable, and unknown availability must remain unknown. Test this in Task 4.
- Multiple tool calls, missing evidence, model-asserted confirmation, and exhausted tool steps must not become unsupported claims or external actions; test this in Task 5.
- Pilot manager endpoints must deny anonymous access and pilot mode must fail closed when OIDC is incomplete; test this in Task 6.

---

## File Structure

- `tests/conftest.py`: configure an isolated temporary database before application modules are imported; reset it between tests.
- `app/ingest/catalog.py`: parse and synchronize the official compressed YML feed.
- `app/ingest/knowledge.py`: crawl approved roots, extract article text, chunk it, and replace successfully fetched pages.
- `app/search.py` and `app/agent/evidence.py`: ranked retrieval and typed evidence records.
- `app/agent/tools.py` and `app/agent/orchestrator.py`: validated tool execution, grounded prompts, bounded multi-tool loop, and persisted citations.
- `app/routes.py`, `app/templates/chat.html`, `app/static/app.js`: customer confirmation and source-link UX; manager routes receive pilot authorization.
- `app/config.py`, `app/auth.py`, `app/main.py`: mode-specific configuration and OIDC.
- `app/ingest/__main__.py`, `app/models.py`: explicit refresh, ingestion-run records, and model-call telemetry; do not delete or rewrite existing local records.
- `Dockerfile`, `.dockerignore`, `.env.example`, `README.md`, `docs/runbook.md`, `docs/cost-estimate.md`: reproducible pilot operation, configuration, backup/restore, and economics.
- `tests/test_*.py`, `tests/evals/`: focused regression tests and a small labeled grounding evaluation set.

## Tasks

### Task 1: Isolate Tests and Clean Configuration

**Files:**
- Create: `tests/conftest.py`
- Create: `tests/test_database_isolation.py`
- Modify: `.env.example`
- Test: `tests/test_database_isolation.py`, full existing pytest suite

**Interfaces:**
- Configure `DATABASE_URL` before importing `app.db`, `app.main`, or test modules that import the global `engine`/`SessionLocal`.
- Reset `Base.metadata` before each test and dispose/clean the temporary database after the session.
- Keep local application startup using its configured database; test configuration must not modify `support_agent.db`.

- [ ] **Step 1: Write failing isolation tests**

Add `test_global_engine_uses_temporary_database` and `test_global_database_starts_empty`. Assert that the test engine points inside a temporary directory, is not `support_agent.db`, and the autouse fixture starts each test with empty application tables.

- [ ] **Step 2: Run the targeted tests and verify failure**

Run: `python -m pytest tests/test_database_isolation.py -q`
Expected: FAIL because the global engine currently uses the application database and test state is shared.

- [ ] **Step 3: Isolate the test database**

Set the temporary SQLite URL at `tests/conftest.py` import time, before application imports. Use pytest hooks to create the temporary directory and dispose the engine before cleanup. Add an autouse fixture that drops and recreates registered metadata for each test.

- [ ] **Step 4: Remove stale sample configuration**

Remove `MANAGER_PASSWORD=demo` from `.env.example` and retain passwordless local development. Do not add a real credential or change the configured application database.

- [ ] **Step 5: Run all tests and verify database isolation**

Run: `python -m pytest -q`
Expected: all tests pass, and `support_agent.db` is unchanged by the test run.

- [ ] **Step 6: Commit**

```bash
git add tests/conftest.py tests/test_database_isolation.py .env.example
git commit -m "test: isolate application database"
```

### Task 2: Import the Real Yandex YML Catalog Safely

**Files:**
- Modify: `app/ingest/catalog.py`
- Modify: `tests/test_catalog_import.py`
- Test: `tests/test_catalog_import.py`

**Interfaces:**
- `ImportResult(created: int, updated: int, deactivated: int, checksum: str)`.
- `import_catalog(session: Session, source: str) -> ImportResult`.
- Stream HTTP responses into a temporary file while calculating SHA-256, then parse local/temporary gzip sources with `gzip.GzipFile` and the standard-library XML parser; keep HTTP timeout and status failures explicit.
- Upsert by the feed offer's stable `id` into `Product.source_key`; preserve the source-provided availability in `Product.attributes["available"]`.
- Tag imported rows with `Product.attributes["catalog_source"]="softline_yml"`. Stage and validate a complete feed before changing rows. On successful complete imports, mark previously tagged Softline-feed offers absent from the feed as `catalog_active=False`; do not delete products or affect records from other sources.
- Map offer SKU/vendor/category/price/currency/URL/parameters and currency/category dictionaries. Preserve unmapped source fields in attributes. Do not infer quantity.

- [ ] **Step 1: Add synthetic YML regression cases**

Add `test_import_catalog_parses_gzipped_yandex_yml`, `test_catalog_reimport_updates_offer_and_deactivates_missing_offer`, and `test_malformed_feed_preserves_last_good_catalog`. Use a small synthetic XML feed with two offers, a currency, a category, and both availability values.

- [ ] **Step 2: Run the targeted tests and verify failure**

Run: `python -m pytest tests/test_catalog_import.py -q`
Expected: the current YAML loader rejects the XML feed, repeated imports do not synchronize existing offers, and malformed-feed rollback behavior is not covered.

- [ ] **Step 3: Implement staged XML parsing and synchronization**

Stream the compressed source to a temporary file while hashing it, then use `gzip.GzipFile` and `xml.etree.ElementTree.iterparse`; validate required offer identifiers and titles, parse prices as `Decimal`, and stage all validated offers before writing. In one transaction, upsert tagged records and mark missing records from this feed inactive.

- [ ] **Step 4: Run catalog tests**

Run: `python -m pytest tests/test_catalog_import.py -q`
Expected: parsing, idempotency, availability mapping, deactivation, and rollback tests pass.

- [ ] **Step 5: Commit**

```bash
git add app/ingest/catalog.py tests/test_catalog_import.py
git commit -m "feat: import Softline YML catalog"
```

### Task 3: Crawl and Chunk Approved Knowledge Pages

**Files:**
- Modify: `app/ingest/knowledge.py`
- Modify: `app/config.py`
- Modify: `.env.example`
- Modify: `app/ingest/__main__.py`
- Modify: `tests/test_knowledge_import.py`
- Test: `tests/test_knowledge_import.py`

**Interfaces:**
- `KnowledgeImportResult(imported_pages: int, updated_pages: int, chunks: int, failed_urls: list[str], complete: bool)`.
- `import_knowledge(session: Session, roots: Sequence[str], max_pages: int = 1000, max_depth: int = 8) -> KnowledgeImportResult`.
- Crawl only same-host, same-approved-path links rooted at the configured Softline Docs root and Store delivery page. Revalidate redirect destinations before accepting response content.
- Extract article headings, paragraphs, lists, and tables; skip scripts, styles, navigation, footer, and widgets. Split into 1,200-character chunks with 150-character overlap and preserve the section heading.
- Store `kind=knowledge`, canonical URL, chunk ordinal, content hash, product-domain/audience metadata, and import timestamp in existing metadata/columns.
- Replace chunks only for successfully fetched pages in a transaction. Keep previous chunks for failed or empty pages; return partial failures and `complete=False` rather than reporting success.
- Keep dialogue examples out of this importer and preserve their `kind=example` marker.

- [ ] **Step 1: Add mocked crawler and parser regression tests**

Add `test_crawler_stays_within_approved_path`, `test_article_extraction_skips_navigation_and_widgets`, `test_reimport_replaces_chunks_without_duplicates`, and `test_failed_page_retains_previous_chunks`. Use `httpx.MockTransport`; no live network calls in tests.

- [ ] **Step 2: Run targeted tests and verify failure**

Run: `python -m pytest tests/test_knowledge_import.py -q`
Expected: current importer does not crawl links, filter non-article content, chunk pages, replace prior chunks, or report page failures.

- [ ] **Step 3: Implement bounded crawl and transactional per-page replacement**

Add canonical URL/path validation, redirect validation, polite request pacing, article extraction, deterministic chunking, and per-page replacement keyed by canonical source URL. Stop at configured page/depth limits and report incomplete crawl.

- [ ] **Step 4: Wire the approved roots and explicit importer command**

Set `.env.example` roots to `https://docs.softline.com/ru-ru/` and `https://store.softline.ru/delivery_info/`. Update `app/ingest/__main__.py` to print the structured import result and exit non-zero when any configured source fails.

- [ ] **Step 5: Run importer tests**

Run: `python -m pytest tests/test_knowledge_import.py tests/test_catalog_import.py -q`
Expected: all import tests pass without network access or changes to the developer database.

- [ ] **Step 6: Commit**

```bash
git add app/ingest/knowledge.py app/config.py app/ingest/__main__.py .env.example tests/test_knowledge_import.py
git commit -m "feat: crawl approved support knowledge"
```

### Task 4: Add Ranked Retrieval and Typed Evidence

**Files:**
- Create: `app/agent/evidence.py`
- Modify: `app/search.py`
- Modify: `app/main.py`
- Modify: `tests/test_search_postgres.py`
- Create: `tests/test_search_evidence.py`
- Modify: `tests/conftest.py`
- Test: `tests/test_search_evidence.py`, `tests/test_search_postgres.py`

**Interfaces:**
- `ProductEvidence` contains `id`, `sku`, `title`, `vendor`, `category`, `price`, `currency`, `available: bool | None`, `source_url`, `attributes`, and `imported_at`.
- `KnowledgeEvidence` contains `chunk_id`, `title`, `excerpt`, `source_url`, `product_domain`, `audience`, and `imported_at`.
- `search_products(session: Session, query: str, filters: dict | None = None, limit: int = 5) -> list[ProductEvidence]`.
- `search_knowledge(session: Session, query: str, limit: int = 5) -> list[KnowledgeEvidence]`.
- `ensure_search_indexes(engine: Engine) -> None` creates idempotent product and knowledge indexes: SQLite FTS5 tables/triggers or PostgreSQL Russian full-text GIN indexes; call it during application initialization after `Base.metadata.create_all()`. No additional service or existing-table column is required.
- Update the test database reset fixture to drop SQLite FTS virtual tables before recreating ORM tables, and explicitly initialize search indexes in search tests.
- Exact SKU/source-key matches rank before textual matches. Exclude only tagged catalog rows with `catalog_active=False`; preserve source-provided `available=False` as an explicit fact and prohibit quote creation for unavailable products. Knowledge retrieval includes only `kind=knowledge`; results are bounded and JSON-serializable.

- [ ] **Step 1: Add failing evidence/search tests**

Add tests proving exact SKU wins over a title substring, Russian keyword search returns the matching chunk, examples and inactive catalog rows are excluded, unavailable products are labeled unavailable and rejected for quotes, excerpts contain only retrieved text, missing availability remains `None`, and the configured maximum result count is enforced.

- [ ] **Step 2: Run targeted tests and verify failure**

Run: `python -m pytest tests/test_search_evidence.py tests/test_search_postgres.py -q`
Expected: current search returns ORM rows, does not rank or filter examples, and does not return typed evidence.

- [ ] **Step 3: Implement search indexes and typed results**

Create dialect-specific full-text indexes for products and knowledge without altering existing table columns. Return evidence models rather than ORM instances; expose only price/source availability values actually stored and include import timestamps.

- [ ] **Step 4: Verify SQLite and PostgreSQL search behavior**

Run: `python -m pytest tests/test_search_evidence.py tests/test_search_postgres.py -q`
Expected: SQLite tests pass; PostgreSQL integration tests run when `TEST_POSTGRES_URL` is configured and otherwise skip with an explicit reason.

- [ ] **Step 5: Commit**

```bash
git add app/agent/evidence.py app/search.py app/main.py tests/conftest.py tests/test_search_evidence.py tests/test_search_postgres.py
git commit -m "feat: return ranked support evidence"
```

### Task 5: Ground Agent Replies and Verify Customer Actions

**Files:**
- Modify: `app/agent/tools.py`
- Modify: `app/agent/orchestrator.py`
- Modify: `app/quotes.py`
- Modify: `app/routes.py`
- Modify: `app/templates/chat.html`
- Modify: `app/static/app.js`
- Modify: `tests/test_agent.py`
- Modify: `tests/test_quotes.py`
- Modify: `tests/test_chat_routes.py`

**Interfaces:**
- Tool outputs serialize `ProductEvidence` and `KnowledgeEvidence` with Pydantic `model_dump(mode="json")`; no ORM `str(...)` serialization.
- `run_turn(...) -> AgentTurnResult` processes every tool call in each model response, appends one result per call, and preserves the existing five-round upper bound.
- Every factual final reply stores deduplicated source citations from retrieved evidence in `Message.citations`; the chat API returns them and the customer UI renders only validated HTTPS links from the approved sources.
- `create_quote_draft(...)` validates product IDs and positive quantities but does not accept a model-supplied confirmation flag. Store a pending quote ID in conversation state and require a subsequent customer-initiated confirmation route, authenticated by that conversation's `session_token`, before forwarding the draft for manager review.
- Present the draft's item/price summary to the customer and persist that preview before enabling confirmation. A confirmed quote remains a draft requiring manager approval; neither the model nor customer confirmation can finalize it.

- [ ] **Step 1: Add failing tool-loop, grounding, citation, and quote-confirmation tests**

Test two tool calls in a single model response, JSON tool output, invalid-tool/retrieval errors, an unsupported query that asks for clarification or escalation, persistence and safe rendering of citations, rejection of `confirmed=true` as proof, rejection of confirmation before a persisted preview or for another conversation, and manager review remaining mandatory.

- [ ] **Step 2: Run targeted tests and verify failure**

Run: `python -m pytest tests/test_agent.py tests/test_quotes.py tests/test_chat_routes.py -q`
Expected: the existing orchestrator ignores all but the first tool call, serializes ORM objects with `str`, does not persist reply citations, and trusts the tool confirmation flag.

- [ ] **Step 3: Implement strict evidence handling and bounded multi-tool processing**

Add grounding instructions for product facts and policies, no-evidence behavior, freshness disclosure, result serialization, per-call tool results, deduplicated citations, and safe handling of invalid or failed calls. Keep the five-round maximum and PII masking.

- [ ] **Step 4: Implement explicit quote confirmation and manager-review state**

Create a customer confirmation endpoint that checks the cookie-bound conversation, pending draft ownership, and a persisted assistant preview containing the draft summary. Add the preview and confirmation control to the customer UI. Remove `confirmed` from the model-call schema and ensure quote drafts remain unapproved; reject quote creation for source-provided unavailable products.

- [ ] **Step 5: Persist and display source links**

Save validated evidence citations on the agent message, return them through the customer messages API, and render them as escaped links with safe URL schemes.

- [ ] **Step 6: Run targeted tests**

Run: `python -m pytest tests/test_agent.py tests/test_quotes.py tests/test_chat_routes.py -q`
Expected: all tests pass, including multiple tool calls, no-evidence handling, citation persistence, and server-verified confirmation.

- [ ] **Step 7: Commit**

```bash
git add app/agent/tools.py app/agent/orchestrator.py app/quotes.py app/routes.py app/templates/chat.html app/static/app.js tests/test_agent.py tests/test_quotes.py tests/test_chat_routes.py
git commit -m "feat: ground replies and verify quote intent"
```

### Task 6: Protect Private Pilot Access

**Files:**
- Create: `app/auth.py`
- Modify: `requirements.txt`
- Modify: `app/config.py`
- Modify: `app/main.py`
- Modify: `app/routes.py`
- Modify: `.env.example`
- Modify: `README.md`
- Create: `tests/test_auth.py`

**Interfaces:**
- Add Authlib for provider-agnostic OIDC. `AUTH_MODE=disabled` is accepted only in development; `AUTH_MODE=oidc` requires issuer, client ID, client secret, redirect URL, signing secret, and `PILOT_MANAGER_EMAILS`. Never store real values in source control.
- Protect `/manager` and `/api/manager/**`; leave the passwordless local customer demo available. In pilot mode, fail startup if OIDC settings are incomplete.

- [ ] **Step 1: Add failing pilot-auth tests**

Test local passwordless mode, anonymous denial on manager routes in pilot mode, authorized OIDC manager access using mocked provider metadata/keys (no live identity provider), and startup rejection for incomplete OIDC settings.

- [ ] **Step 2: Run targeted tests and verify failure**

Run: `python -m pytest tests/test_auth.py -q`
Expected: manager APIs are currently unauthenticated and pilot auth does not exist.

- [ ] **Step 3: Implement configurable OIDC access**

Add provider-agnostic OIDC login/callback and signed session handling; enforce the configured manager allowlist on manager pages and APIs. Validate OIDC state, issuer, audience, and callback using Authlib's verified client flow. Do not implement or claim a provider-specific deployment before the provider and callback URL are supplied.

- [ ] **Step 4: Verify local and pilot auth behavior**

Run: `python -m pytest tests/test_auth.py -q`
Expected: anonymous manager access is rejected in pilot mode, configured allowlisted OIDC access succeeds, and local passwordless mode remains unchanged.

- [ ] **Step 5: Document auth configuration**

Document local mode versus protected pilot mode and the required OIDC environment values in `.env.example` and `README.md`. Do not add real credentials.

- [ ] **Step 6: Commit**

```bash
git add app/auth.py app/config.py app/main.py app/routes.py requirements.txt .env.example README.md tests/test_auth.py
git commit -m "feat: protect pilot manager access"
```

### Task 7: Add Explicit Refresh and Pilot Operations

**Files:**
- Create: `Dockerfile`
- Create: `.dockerignore`
- Create: `docs/runbook.md`
- Modify: `app/models.py`
- Modify: `app/main.py`
- Modify: `app/ingest/__main__.py`
- Modify: `README.md`
- Create: `tests/test_operations.py`

**Interfaces:**
- `python -m app.ingest refresh` runs catalog and knowledge refresh explicitly, records per-source attempt/success/count/checksum/error data in a new additive ingestion-run table, and exits non-zero on failure. Do not add in-process schedulers.
- Persist failure status in a separate transaction so a failed import does not erase its operational record.
- `/health` remains a liveness check; add `/ready` for database/readiness checks.
- Build a portable container image that receives `DATABASE_URL` and secrets only through environment/runtime configuration.
- The runbook documents external scheduling, TLS/access prerequisites, backup/restore, import failure response, manager handoff, and the still-unconfirmed NetAngels-specific steps.

- [ ] **Step 1: Add failing operations tests**

Test readiness failure when the database is unavailable, structured import-run records including persisted failure status, and non-zero refresh exit on source failure.

- [ ] **Step 2: Run targeted tests and verify failure**

Run: `python -m pytest tests/test_operations.py -q`
Expected: no refresh/readiness operation or persisted import status currently exists.

- [ ] **Step 3: Add ingestion-run records, refresh command, and readiness**

Persist attempt/success status, row/page/chunk counts, duration, checksum, and error summary without deleting imported data. Add the explicit refresh command and `/ready`; propagate failures to a non-zero CLI result and logs.

- [ ] **Step 4: Add portable container and operational documentation**

Document external scheduler setup, database backup/restore, source refresh monitoring, TLS, manager handoff, and host/provider details that remain to be confirmed. Add the Dockerfile and ensure no secrets enter the image.

- [ ] **Step 5: Run operations and full-suite tests**

Run: `python -m pytest tests/test_operations.py -q`
Then run: `python -m pytest -q`
Expected: operational tests and full suite pass; local demo remains passwordless and pilot manager endpoints remain protected.

- [ ] **Step 6: Commit**

```bash
git add Dockerfile .dockerignore docs/runbook.md app/models.py app/main.py app/ingest/__main__.py README.md tests/test_operations.py
git commit -m "feat: add support pilot operations"
```

### Task 8: Measure Grounding Quality and Operating Cost

**Files:**
- Create: `tests/evals/grounded_support_cases.jsonl`
- Create: `tests/test_grounded_evaluation.py`
- Create: `docs/cost-estimate.md`
- Modify: `app/models.py`
- Modify: `app/config.py`
- Modify: `app/agent/orchestrator.py`
- Modify: `README.md`

**Interfaces:**
- Add an additive `ModelCall` table for each provider request with model, input/output tokens, tool-call count, latency, configured per-million token rates, rate-version label, and computed cost. Preserve existing `LlmUsage` rows and schema.
- Evaluation cases use synthetic questions and current imported evidence; cover exact SKU, price, ambiguity, delivery/payment/refund, Softline Docs domain separation, unavailable evidence, source freshness, citation, escalation, and safe quote drafting.
- `docs/cost-estimate.md` reports low/expected/high monthly scenarios at 100/1,000/10,000 conversations, separates model, hosting, backups, and ingestion, and names model/host/pricing dates and assumptions. Keep NetAngels plan and expected actual traffic marked unconfirmed until supplied; when live usage or pricing is unavailable, label scenario token counts as assumptions rather than measurements.

- [ ] **Step 1: Add evaluation fixtures and telemetry assertions**

Add cases and assertions that exact facts require matching evidence and citations, unsupported facts abstain/escalate, and each model call records token usage, tool calls, latency, rate version, and cost.

- [ ] **Step 2: Run targeted evaluation tests and verify failure**

Run: `python -m pytest tests/test_grounded_evaluation.py -q`
Expected: current model usage lacks latency/tool-call/rate-version fields, and there is no repeatable grounding evaluation set.

- [ ] **Step 3: Implement additive per-call telemetry**

Create a new `ModelCall` table rather than altering or rewriting existing usage rows. Record the configured rates and measured latency for every provider call; keep zero rates explicitly labeled as unconfigured rather than real costs.

- [ ] **Step 4: Run the evaluation set and produce the cost report**

Run: `python -m pytest tests/test_grounded_evaluation.py -q`
Expected: evaluation cases pass with the fake client and imported test evidence. Document scenario formulas, measured token averages, current public model prices, host assumptions, uncertainty range, and a proposed budget alert threshold.

- [ ] **Step 5: Run final acceptance checks**

Run: `python -m pytest -q`
Manually verify: import result status; exact-SKU response with citation; policy response with citation; unsupported question escalates; quote confirmation requires customer action and still awaits manager review; anonymous pilot manager access is denied.
Expected: tests pass and each of the six rubric criteria has explicit evidence recorded in the README/runbook/cost report.

- [ ] **Step 6: Commit**

```bash
git add tests/evals/grounded_support_cases.jsonl tests/test_grounded_evaluation.py docs/cost-estimate.md app/models.py app/agent/orchestrator.py README.md
git commit -m "test: measure grounding and pilot economics"
```

## Execution Order

Run Tasks 1 through 8 in order: database isolation is a prerequisite for reliable ingestion and auth tests; imported records precede retrieval; retrieval precedes the agent workflow; pilot access and operations consume the completed import and action contracts; evaluation and economics depend on the observable final flow. Do not deploy publicly or claim pilot readiness until the identity provider, access allowlist, host, and secrets are configured and verified.
