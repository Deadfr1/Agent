# Grounded Support Agent Design

## Intent

Make the support agent answer from the current product catalog and approved
support documents, and make any consequential action depend on verified data
and customer intent. The current local runtime uses `sqlite:///./support_agent.db`.
It contains only three product rows and nine knowledge chunks that appear to
come from test imports; `KB_URLS` is empty. This database is not yet a real
support knowledge base. The user has now specified the complete Yandex YML
catalog feed and both the Store delivery page and Softline Docs root as sources.
The feed was checked: it is gzip-compressed XML with `yml_catalog`/`shop` and
`offer` records, not YAML. Offers include identifiers, price, currency and an
`available` attribute; the existing YAML importer cannot parse it.

The current tools search with SQL substring matching. Search results are ORM
objects, but the orchestrator serializes them with `str(...)`, so product
fields and document text are not reliably given to the model. Knowledge search
also includes imported dialogue examples. Quote creation trusts a
model-supplied `confirmed` flag. The current HTML importer sees a large
server-rendered response, but takes text indiscriminately and does not split,
rank, or deduplicate articles.

The target is "Excellent" on all six supplied rubric criteria: task fit,
technical correctness, pilot readiness, product maturity, agent autonomy, and
economics. The user selected all public Softline Docs domains, the Store
delivery page, and a private pilot with authorization; NetAngels is the likely
hosting platform, but is not yet final.

## Goals

- Load the configured product feed and operator-approved support URLs into the
  same database the application uses.
- Parse the actual compressed Yandex YML XML feed, including the source's
  `available` boolean. Do not invent a stock quantity that the feed does not
  provide.
- Make imports repeatable: re-importing the same source updates its records
  rather than multiplying duplicate products or documents.
- Retrieve structured product facts from SQL and support facts from approved
  knowledge documents across the selected public documentation domains; keep
  dialogue examples out of factual retrieval.
- Preserve product-domain and audience metadata across the broad docs corpus so
  answers about Store purchases are not confused with merchant API operations,
  subscriptions, payments, or Softline ID administration.
- Pass compact, typed, source-attributed tool results to the model.
- Require the agent to use evidence for prices, product attributes, and policy
  answers; ask a clarifying question or escalate when evidence is missing or
  stale.
- Persist and show source citations with agent replies.
- Make quote confirmation a server-verified conversation event, not a boolean
  the model can assert.
- Isolate tests from the developer's configured database so test fixtures
  cannot pollute real data.
- Keep the local demo mode separate from a protected private-pilot deployment.
- Provide a deployable, observable pilot with a safe refresh job, health checks,
  backups, access control, and an evidence-based cost estimate.
- Demonstrate bounded multi-step agent workflows across catalog and
  documentation tools.

## Non-goals

- A separate vector database, embeddings, or a reranking service in the first
  implementation.
- Claims about stock quantity, delivery dates, or other fields that the
  configured feed does not actually provide.
- Automatic ordering, payment, or issuing a customer-ready quote. Quotes remain
  drafts requiring manager review.
- Automatic deletion of existing database records during rollout.

## Constraints

- Keep the existing FastAPI, SQLAlchemy, SQLite/PostgreSQL support, and
  OpenRouter integration; do not add a service dependency without measured need.
- `FEED_URL` is the canonical product source. Configure
  `https://store.softline.ru/feeds/Softline.yml.gz`.
- Crawl only public HTML pages under `https://docs.softline.com/ru-ru/` and
  `https://store.softline.ru/delivery_info/`; do not follow links to account,
  payment, or merchant actions that require credentials or perform side effects.
- Configure and run crawling/import explicitly or on a schedule; do not fetch
  external sources on application startup or on each customer request.
- Preserve PII masking before sending conversation text to the model.
- Map the feed's offer `available` attribute only as source-provided
  availability, not quantity on hand.
- Existing `create_all()` startup does not migrate existing tables. Avoid
  unnecessary schema changes; if a new indexed/typed field is required, provide
  an explicit SQLite/PostgreSQL-compatible migration.
- Preserve passwordless local demonstration while protecting manager and
  operational endpoints in the private pilot. Do not hard-code credentials.
- The private-pilot identity provider is not selected yet. Keep the integration
  configurable, and do not mark the pilot deployable until OIDC/SSO or protected
  reverse-proxy access is configured and verified.
- NetAngels is a likely host, not a confirmed final platform. Keep the app
  portable and make host-specific cost claims only after the plan and expected
  request volume are known.

## Approaches

1. **Patch the current substring search.** Serialize ORM results, add a
   grounding prompt, and keep `contains()` retrieval. This is the smallest
   change, but repeated document imports and poor ranking leave factual recall
   weak.
2. **Hybrid, database-backed retrieval (recommended).** Keep exact product
   facts in relational rows; use deterministic exact-SKU/filter matching and
   ranked text retrieval for products; deduplicate and chunk approved support
   pages, then use database-native or portable full-text/keyword search.
   Return normalized JSON with source, freshness, and typed values. This fixes
   the current evidence gap without another service and can be evaluated on
   the actual feed and support pages.
3. **Semantic/vector RAG.** Embed catalog text and documents and add vector
   retrieval/reranking. This may improve recall for a large or highly varied
   corpus, but adds an embedding pipeline, index lifecycle, and operational
   dependency before current data quality or retrieval recall has been measured.

**Recommendation:** use approach 2. Add embeddings only if a small, labeled
question set shows a material recall gap after hybrid retrieval is working.
The user selected the configured feed, all public Softline Docs domains, and
the Store delivery page. The proposed hybrid architecture is the assistant's
recommendation and remains subject to user approval.

## Behavior and implementation design

### Ingestion and data quality

- Keep catalog and knowledge imports explicit; do not fetch external sources at
  application startup.
- Replace the YAML-only catalog parser with a streaming parser for the actual
  gzip-compressed Yandex YML XML. Stage and validate all offers before an
  atomic upsert keyed by the feed's stable offer ID. Map SKU/vendor/category/
  price/currency/URL/parameters and the source `available` flag. Parse root
  currency/category dictionaries so stored values are meaningful; preserve
  source fields not yet mapped in product attributes.
- Run feed synchronization through a single scheduled job (NetAngels cron or
  equivalent deployment scheduler) with a manual command for operators. Avoid
  in-process timers that could run once per web worker. Record last attempt,
  last success, row counts, duration, and source checksum; leave the last good
  catalog intact on fetch or parse failure.
- Validate the full feed/document response before replacing records for that
  source. Commit each source update atomically.
- Upsert products using the feed's stable `source_key`; preserve `imported_at`
  as the freshness indicator.
- Crawl public pages only within the configured host/path allowlist, with
  bounded page count/depth, request timeouts, and polite rate limiting. Exclude
  navigation, footer, scripts, widgets, and non-article boilerplate.
- Parse pages into meaningful text chunks. Store canonical source URL, title,
  product domain/audience, chunk ordinal, content hash, and `kind=knowledge` in
  existing metadata. Replace a source's old chunks transactionally on
  re-import so repeated imports do not accumulate duplicates.
- Refresh the documentation corpus on a configurable schedule with a manual
  operator command. On a partial crawl failure, retain last known-good chunks
  for failed pages and report the failure.
- Keep imported dialogue examples separate from evidence retrieval. They may
  inform response style only if explicitly selected for that purpose; they
  cannot establish product or policy facts.
- Report source, counts, failures, and import timestamp so operators can tell
  whether the data the agent sees is current. Do not silently treat an empty
  source list or failed import as successful ingestion.
- Move tests that write through the global engine/session onto isolated
  temporary databases. Leave existing local records untouched during this
  change; any cleanup of probable old test rows requires a separate reviewed
  operation.

### Retrieval and tool contract

- `search_products` should prioritize exact SKU/source key, then apply
  structured vendor/category/currency filters and rank textual matches. Return
  only useful fields: product ID, SKU, title, vendor, category, price,
  currency, source URL, attributes, and imported timestamp.
- Availability may be returned only when the feed provides a clearly mapped
  availability value. Otherwise return it as unknown/absent, never infer it
  from a product match.
- `search_knowledge` should search only `kind=knowledge`, rank matching
  chunks, and return title, excerpt, canonical URL, and import timestamp.
- All tools return JSON-serializable values, not SQLAlchemy model instances.
  Validate each call, keep result counts bounded, and return explicit
  `no_evidence` results instead of success-shaped empty claims.
- Process every tool call in a model response and provide a result for each
  call before asking the model to continue.
- Preserve the bounded tool loop. Invalid calls, retrieval errors, and exhausted
  steps must not become fabricated factual answers.

### Answer and action policy

- Add a system instruction that product price/attributes must come from
  `search_products`/`get_product`, and policies must come from retrieved
  knowledge. If evidence is absent, ask a focused clarification or escalate.
- Include source citations with factual replies, persist them in
  `Message.citations`, and render the links in the customer chat.
- Escalate when the source is missing, conflicting, stale under an agreed
  freshness policy, or the request requires an unsupported action.
- Generate quote drafts only from database product IDs and validated positive
  quantities. Track the quote and awaiting-confirmation state server-side.
  Accept confirmation only from an explicit customer message after the quote
  details were presented; never trust a tool argument alone as proof of consent.
- Keep manager approval mandatory before a quote is treated as final.

### Pilot operations and economics

- Keep local test mode convenient and isolated. The private pilot must protect
  manager APIs and operational controls with a deployment-appropriate identity
  mechanism, store secrets outside source control, and use TLS.
- Provide a containerized or otherwise reproducible deployment, database
  backup/restore procedure, health/readiness endpoints, structured logs,
  bounded timeouts/retries, and an operational runbook for import failures and
  manager handoff.
- Track per-turn model name, input/output tokens, tool calls, latency, and cost.
  Use versioned model rates rather than silently treating zero-valued default
  rates as real economics. Keep prompt/tool payloads free of raw PII.
- Estimate monthly cost for at least low/expected/high conversation-volume
  scenarios. Separate LLM cost from host, database, backups, and scheduled
  ingestion. NetAngels prices and the actual model rate/volume remain
  assumptions until confirmed; show assumptions and ranges rather than false
  precision.
- Define an operational budget/alert threshold and a maximum tool-step/token
  budget per conversation.

### Rubric evidence

| Criterion | Evidence required for "Excellent" |
|---|---|
| Partner-task fit | Document supported customer intents, boundaries, and source ownership; cover the Store and selected Softline Docs domains. |
| Technical correctness | Tests for real feed parsing, safe/idempotent imports, grounded retrieval, action confirmation, failure handling, and supported database dialects. |
| Pilot readiness | Reproducible deployment, protected pilot access, externalized secrets, health checks, backup/restore, scheduled sync, and runbook. |
| Product maturity | Usable customer/manager flow, citations, reliable empty/error states, and a measured end-to-end acceptance suite. |
| Agent autonomy | A bounded multi-step workflow that can search, compare, retrieve policy, produce a cited answer, and safely hand off or draft a quote. |
| Economics | Measured token costs plus transparent low/expected/high hosting and ingestion scenarios with a budget threshold. |

## Validation and success criteria

- Re-importing the same product feed preserves one row per source key and
  updates changed price/attributes.
- Re-importing an approved page replaces its chunks rather than duplicating
  them; an empty/failed source leaves the prior working data intact.
- A known SKU returns the exact stored SKU, price, currency, and source; an
  unknown SKU does not produce an invented product.
- A policy answer is grounded in a retrieved chunk with a visible citation.
- A query about merchant/API documentation is routed to its documented domain
  and is not answered from Store purchasing policy.
- Dialogue examples cannot be returned as factual evidence.
- The source `available` flag is reported accurately; unknown stock quantity
  is never invented.
- A quote cannot be created from a model-supplied `confirmed=true` without
  server-recorded customer confirmation.
- Tests use isolated databases and do not change `support_agent.db`.
- A small labeled evaluation set covers exact SKU, ambiguous product, price,
  store order/payment/delivery/refund, Softline Docs product domains, missing
  evidence, freshness, and escalation.
- The six rubric criteria above have explicit pass evidence; cost figures name
  model, host, volume, and pricing assumptions.

## Remaining builder choices

- Define crawl boundaries and exclusions for all public Softline Docs
  categories, including merchant/API material.
- Select the simplest ranked-search implementation compatible with both
  SQLite and PostgreSQL; document any dialect-specific path.
- Define the freshness threshold for price/policy data from source update
  cadence; when unknown, expose the import timestamp instead of asserting
  freshness.
- Confirm NetAngels plan/region and expected monthly request volume before
  finalizing deploy and cost figures. The user chose to leave the pilot identity
  provider TBD; credentials must not be requested or committed.
