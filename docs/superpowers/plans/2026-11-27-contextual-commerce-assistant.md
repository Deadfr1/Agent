# Contextual Commerce Assistant Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ground per-product purchase answers and recommendations in current Store product pages while keeping customer and manager views synchronized.

**Architecture:** Keep the YML feed as the catalog source and preserve separately cached, explicitly extracted product-page details in product attributes. Add bounded on-demand detail refresh, contextual agent tools, persisted product-card snapshots, and polling/history endpoints; keep scheduled catalog refresh outside web-worker startup.

**Tech Stack:** Python, FastAPI, SQLAlchemy, Pydantic, httpx, standard-library HTML parsing, pytest, browser-based UI verification.

**Spec:** [2026-11-27-contextual-commerce-assistant-design.md](../specs/2026-11-27-contextual-commerce-assistant-design.md)

## Global Constraints

- Product-page fetches use only existing product URLs on HTTPS `store.softline.ru`; validate redirects and bound timeouts and response size.
- Product detail freshness is 24 hours; scheduled YML refresh is every six hours by default.
- A feed `available` flag is source-reported offer availability, not stock, checkout acceptance, or fulfillment.
- Fetch failure is not proof of no purchase restriction; preserve last known-good details and label stale evidence.
- Routine buyer-status clarification must not escalate to a manager.
- Show at most three recommendation cards, and only when a source establishes the product relationship.
- The manager and customer pages poll every three seconds and must not overwrite unsent text.
- Local QA uses the isolated `real-data-ui-live.sqlite` database and binds only to `127.0.0.1:8006`; do not use or alter the configured working database.
- Do not add a dependency for HTML parsing or scheduling.

## Review Focus

- **A product URL redirects off the approved Store host:** reject the redirect; test in Task 1.
- **A detail fetch fails with no cache or only stale cache:** distinguish unavailable/stale from a verified unrestricted product; test in Task 1.
- **YML re-import replaces product attributes:** preserve cached `page_details`; test in Task 1.
- **Buyer type appears earlier in the conversation or conflicts with the latest message:** use the most recent unambiguous context or ask a natural clarification; test in Task 3.
- **No verified recommendation exists or a card lacks price/availability:** omit the card or field instead of guessing; test in Task 3.

---

### Task 1: Add safe product-page detail retrieval and caching

**Files:**
- Create: `app/ingest/product_details.py`
- Modify: `app/agent/evidence.py`
- Modify: `app/ingest/catalog.py`
- Test: `tests/test_product_details.py`
- Test: `tests/test_catalog_import.py`

**Interfaces:**
- Produces `ProductPageDetails` with `source_url`, `checked_at`, optional explicit `buyer_eligibility`, `benefits`, and source-linked `related_products`.
- Produces `ProductDetailsResult` with `status` (`fresh`, `stale`, or `unavailable`) and optional details.
- `parse_product_page(html: str, source_url: str, checked_at: datetime) -> ProductPageDetails`
- `async refresh_product_details(session: Session, product_id: int, *, now: datetime | None = None, client: httpx.AsyncClient | None = None) -> ProductDetailsResult`
- `async execute_product_details_tool(session: Session, arguments: str) -> tuple[dict[str, Any], None]`; the orchestrator awaits it for `get_product_details`.
- Store the serialized result at `Product.attributes["page_details"]`. Keep the page source and evidence text for each extracted restriction, benefit, or relationship.

- [ ] **Step 1: Write failing parser, cache, and feed-preservation tests**

Add tests named:
- `test_parse_product_page_extracts_explicit_buyer_restriction_and_vat_benefit`: parse the CS-W2120A page fixture into the explicit “legal entities and individual entrepreneurs only” restriction and the “22% VAT can be returned” benefit, retaining the source URL and checked time.
- `test_parse_product_page_keeps_only_source_linked_product_relationships`: return a related product only when the page marks the link with an explicit relationship.
- `test_refresh_product_details_rejects_redirect_outside_store_host`: reject external redirects and do not change the cache.
- `test_refresh_product_details_uses_fresh_cache_and_preserves_stale_cache_on_error`: skip fetch inside 24 hours; on refresh error retain last known-good details with `stale` status.
- `test_refresh_product_details_returns_unavailable_without_cache_on_error`: a failed fetch with no prior details returns `unavailable`, not unrestricted eligibility.
- `test_catalog_reimport_preserves_cached_page_details`: a YML update changes feed fields but leaves `attributes["page_details"]` intact.

- [ ] **Step 2: Run the focused tests and verify they fail for the missing behavior**

Run: `python -m pytest tests/test_product_details.py tests/test_catalog_import.py -q`
Expected: new product-detail module/tests fail; catalog re-import currently replaces the cached detail namespace.

- [ ] **Step 3: Implement typed extraction, bounded fetch, cache policy, and safe YML upsert**

Use the existing public product URL only; validate HTTPS, exact host, every redirect, response size, and timeout. A fresh cache is valid for 24 hours. On a failed refresh, return stale cached details if present, otherwise `unavailable`; log fetch errors without converting them into purchase-policy facts. Preserve `page_details` when catalog import replaces feed-owned attributes.

- [ ] **Step 4: Run the focused tests**

Run: `python -m pytest tests/test_product_details.py tests/test_catalog_import.py -q`
Expected: all product detail, redirect, stale-cache, and re-import preservation tests pass.

---

### Task 2: Run periodic catalog refresh outside the web server

**Files:**
- Create: `app/ingest/scheduler.py`
- Modify: `app/ingest/__main__.py`
- Modify: `app/config.py`
- Modify: `.env.example`
- Modify: `README.md`
- Test: `tests/test_ingest_scheduler.py`

**Interfaces:**
- Add `catalog_refresh_interval_hours` to `Settings`, sourced from `CATALOG_REFRESH_INTERVAL_HOURS` with default `6`.
- Add `run_catalog_scheduler(interval_hours: float, *, run_once: Callable[[], bool], wait: Callable[[float], None]) -> None`. It runs the existing catalog-only import immediately, logs/reports its result, waits the configured interval, and continues after a failed import.
- Add `python -m app.ingest schedule` as the scheduler entry point; do not run it from FastAPI lifespan or per web worker.

- [ ] **Step 1: Write failing scheduler tests**

Add `test_catalog_scheduler_refreshes_immediately_and_repeats_at_interval` using injected `run_once` and `wait` functions; verify the first refresh occurs immediately and the next wait is `6 * 60 * 60` seconds. Stop the test loop by having the fake wait raise a dedicated sentinel after the second refresh. Add `test_catalog_scheduler_continues_after_failed_import` and `test_catalog_scheduler_rejects_non_positive_interval`.

- [ ] **Step 2: Run the focused tests and verify they fail**

Run: `python -m pytest tests/test_ingest_scheduler.py -q`
Expected: the scheduler module and configured interval are missing.

- [ ] **Step 3: Implement the scheduler command and document local operation**

Reuse the existing catalog-only import command and ingestion-run logging. Keep failures visible and keep the last good catalog intact. Document separate local commands for the app and scheduler, both using the isolated QA `DATABASE_URL`.

- [ ] **Step 4: Run scheduler and ingestion tests**

Run: `python -m pytest tests/test_ingest_scheduler.py tests/test_catalog_import.py -q`
Expected: scheduler interval and catalog-import tests pass.

---

### Task 3: Make eligibility answers contextual and add evidence-backed recommendations

**Files:**
- Modify: `app/agent/evidence.py`
- Modify: `app/agent/tools.py`
- Modify: `app/agent/orchestrator.py`
- Test: `tests/test_agent.py`

**Interfaces:**
- Add `ProductCardEvidence` containing product ID, title, source URL, optional SKU/price/currency/availability, and evidence-backed reason.
- Add a `get_product_details` tool that calls `refresh_product_details` and returns fresh/stale/unavailable status with cited page evidence.
- Add a `recommend_products` tool that resolves only source-linked related product URLs to active catalog rows and returns at most three `ProductCardEvidence` records.
- Add `product_cards: list[ProductCardEvidence]` to `AgentTurnResult`.
- In `run_turn`, await the asynchronous details tool and preserve existing handling for synchronous tools.

- [ ] **Step 1: Write failing contextual-answer and recommendation tests**

Add tests named:
- `test_agent_uses_prior_buyer_status_and_explicit_product_restriction`: a prior customer message identifying as a physical person plus CS-W2120A page evidence must not be replaced by a generic no-data answer.
- `test_agent_uses_business_buyer_context_and_attributes_vat_benefit`: prior legal-entity/individual-entrepreneur context permits the page-backed eligibility response and the benefit is attributed to the source rather than guaranteed.
- `test_agent_asks_naturally_when_buyer_type_is_unknown`: the product URL is included, a buyer-type clarification is asked, and the conversation is not escalated.
- `test_agent_asks_when_buyer_context_conflicts`: contradictory buyer types in the conversation produce a focused clarification rather than an assumed status.
- `test_recommend_products_returns_only_explicitly_related_active_items`: unrelated, inactive, or unlinked products are excluded; unknown price/availability remains absent; at most three cards are returned.
- `test_agent_result_contains_only_retrieved_product_cards`: the returned cards correspond to the recommendation tool result and contain no duplicates.

- [ ] **Step 2: Run the focused tests and verify they fail**

Run: `python -m pytest tests/test_agent.py -q`
Expected: current eligibility gate overwrites the answer, and no detail or recommendation tool exists.

- [ ] **Step 3: Implement the contextual agent and tool contracts**

Remove `_BUYER_CATEGORY_PATTERN`, `_PURCHASE_INTENT_PATTERN`, the fixed eligibility reply, and the final-response override. Update `_SYSTEM_PROMPT` to use prior customer context, call `get_product_details` for restrictions/benefits, offer natural follow-up questions rather than routine manager handoff, and call `recommend_products` only when genuinely useful and supported by relationship evidence. Persist tool citations and return only tool-sourced cards.

- [ ] **Step 4: Run agent and tool tests**

Run: `python -m pytest tests/test_agent.py -q`
Expected: all existing agent tests and new context/detail/recommendation tests pass.

---

### Task 4: Persist product cards and expose cookie-bound conversation history

**Files:**
- Modify: `app/models.py`
- Modify: `app/agent/orchestrator.py`
- Modify: `app/routes.py`
- Test: `tests/test_chat_routes.py`
- Test: `tests/test_manager_routes.py`

**Interfaces:**
- Add a `MessageProductCard` table with `message_id`, `product_id`, `position`, and a JSON card snapshot; cascade card rows with their agent message. `Base.metadata.create_all()` must create the new table without altering existing tables.
- Add `GET /api/chat/history`, scoped to the current `session_token` cookie; return `[]` if no customer conversation exists.
- `POST /api/chat` returns `product_cards` as well as text/citations.
- Manager conversation responses include the persisted card snapshots for each agent message.

- [ ] **Step 1: Write failing route and persistence tests**

Add tests named:
- `test_chat_history_is_cookie_scoped_and_includes_product_cards`: history restores message IDs, citations, and product-card snapshots for the matching cookie and returns `[]` for a different or absent cookie.
- `test_chat_response_returns_persisted_product_cards`: a mocked agent turn returns cards and the card snapshot is saved with the agent message.
- `test_manager_conversation_includes_product_cards`: the manager transcript includes the same card snapshot as customer history.

- [ ] **Step 2: Run the focused route tests and verify they fail**

Run: `python -m pytest tests/test_chat_routes.py tests/test_manager_routes.py -q`
Expected: the history route and card storage/response fields are missing.

- [ ] **Step 3: Implement card persistence and cookie-bound history**

Use an additive `MessageProductCard` table rather than changing existing message columns. Keep ownership checks bound to the session cookie; do not allow a supplied conversation ID to expose another customer's messages.

- [ ] **Step 4: Run the focused route tests**

Run: `python -m pytest tests/test_chat_routes.py tests/test_manager_routes.py -q`
Expected: history, cookie isolation, and matching manager/customer card snapshots pass.

---

### Task 5: Render customer cards and keep both browser views live

**Files:**
- Modify: `app/static/app.js`
- Modify: `app/static/manager.js`
- Modify: `app/static/style.css`
- Modify: `app/templates/chat.html`
- Test: `tests/test_chat_routes.py`
- Test: `tests/test_manager_routes.py`

**Interfaces:**
- Customer UI loads `/api/chat/history` on startup, polls it every three seconds, and reconciles messages by ID without duplicating them or replacing unsent input.
- Customer UI renders at most three product cards in an accessible horizontal carousel; links must pass the existing Store URL safety checks.
- Manager UI refreshes its queue and active transcript every three seconds, renders the same persisted card snapshots, preserves unsent reply text, and keeps the selected conversation selected.

- [ ] **Step 1: Add failing markup/API contract tests**

Add `test_chat_template_exposes_accessible_product_carousel_region`: provide a labelled region for recommendations and preserve the existing composer.

- [ ] **Step 2: Run the focused tests and verify they fail**

Run: `python -m pytest tests/test_chat_routes.py tests/test_manager_routes.py -q`
Expected: no recommendation region exists. Also capture the browser baseline with one customer page and one manager page: messages do not appear in the other view until a manual reload.

- [ ] **Step 3: Implement customer restoration, polling, carousel, and manager polling**

Render DOM nodes with `textContent` and validated same-origin/Store URLs; do not inject source HTML. Keep polling sequential, update active IDs from server data, and leave both composers untouched.

- [ ] **Step 4: Run the focused route tests and exercise the UI**

Run: `python -m pytest tests/test_chat_routes.py tests/test_manager_routes.py -q`
Expected: markup/API tests pass. Browser check: send a message in `/chat`, observe it in `/manager` within three seconds, reply as manager, and observe it in `/chat` without a reload; verify unsent text survives polling and cards match.

---

### Task 6: Verify the full real-data QA workflow and leave the paired pages running

**Files:**
- Modify: `app/agent/orchestrator.py`
- Test: `tests/test_agent.py`
- Use the existing isolated QA database and browser pages.

**Interfaces:**
- Start the app with `DATABASE_URL` pointing to the existing isolated `real-data-ui-live.sqlite`; bind to `127.0.0.1:8006`.
- Start the catalog scheduler as a separate process with the same QA database.
- Keep one `/chat` page and one `/manager` page open against the same app instance.
- Use the existing `run_turn` history and `execute_product_details_tool` interfaces. Keep persisted messages in chronological order and resolve a unique product from current product-search results or an earlier product-page citation.

- [ ] **Step 1: Write failing regression tests for enforced product evidence and context**

Add tests named:
- `test_agent_fetches_product_details_when_model_omits_tool_for_policy_question`: when the model searches a product but skips `get_product_details`, the orchestrator still retrieves its official page before returning a purchase-eligibility answer; a catalog availability flag alone must not produce a purchasability claim.
- `test_agent_uses_prior_product_context_for_eligibility_and_vat_followup`: a follow-up that refers to a product from an earlier citation and asks hypothetically about ordering as an IP and VAT uses that product's page evidence, attributes the VAT statement, and does not substitute unrelated return-policy evidence.
- `test_agent_preserves_early_buyer_context_after_long_conversation`: all persisted messages, including an early explicit buyer type, remain in chronological order in the model input after many intervening turns.
- `test_agent_asks_to_select_product_when_policy_context_is_ambiguous`: multiple matching products produce a focused clarification and leave the conversation open.
- `test_agent_does_not_claim_eligibility_when_auto_detail_is_unavailable`: a failed page check does not become an unrestricted/purchasable claim or a routine manager handoff.
- `test_agent_does_not_escalate_routine_product_policy_question`: a model-requested handoff for a normal buyer-type clarification leaves the conversation open and asks for the missing product context.
- `test_agent_gives_general_purchase_guidance_before_asking_for_product`: an unrelated knowledge citation cannot support buyer requirements; provide cautious general guidance and ask for the product.
- `test_agent_does_not_reuse_product_policy_for_checkout_failure`: a checkout failure after a product discussion does not replay that product's eligibility answer.
- `test_agent_handles_checkout_failure_with_an_empathic_next_step`: acknowledge a failed checkout, state that the app cannot inspect the cart, and ask for the displayed error without routine escalation.
- `test_agent_returns_unavailable_evidence_when_detail_cache_commit_fails`: a page-detail database write failure is logged and downgraded to unavailable evidence after rollback.
- `test_agent_prompt_requires_specific_empathy_without_unsupported_promises`: the system prompt directs the agent to acknowledge a customer's stated inconvenience briefly, offer one available next step, avoid canned apologies and false promises, address the customer politely, and identify as AI if asked.

- [ ] **Step 2: Run the focused tests and verify the missing enforcement**

Run: `python -m pytest tests/test_agent.py -q`
Expected: the long-history test confirms the existing history behavior; omitted-tool, contextual VAT, ambiguous-product, and unavailable-detail regressions fail because policy answers are not yet guarded by mandatory page evidence. The style-contract test fails because the current prompt lacks the empathy and no-false-promises rules.

- [ ] **Step 3: Implement the narrow orchestrator guard**

For eligibility and page-stated VAT questions, resolve one product from the current search result or prior product-page citation and run `get_product_details` even when the model omits it. Keep all existing conversation messages in chronological order. Use only the retrieved page details for a concise, conditional response; if no product is identified, give the cautious general purchase guidance and ask which product to check, ignoring unrelated knowledge citations. If the product is ambiguous or details are unavailable, explain the uncertainty and ask a focused follow-up without routine escalation. If the detail-cache write raises `SQLAlchemyError`, roll back and answer with explicit unavailable evidence rather than a success-shaped response. Do not treat catalog availability as purchase confirmation. Distinguish reported checkout failures from buyer-eligibility questions so earlier product evidence cannot answer a troubleshooting request; ask for the visible error and do not imply access to cart or order status. Extend `_SYSTEM_PROMPT` with the approved empathy rules: specific brief acknowledgement, one available next step, polite address, no canned sympathy or unsupported promises, honest AI identity, and no requests for complete card data or one-time codes.

- [ ] **Step 4: Run the focused agent tests**

Run: `python -m pytest tests/test_agent.py -q`
Expected: the required detail retrieval, prior-product follow-up, VAT attribution, and full-history tests pass.

- [ ] **Step 5: Run the complete test suite**

Run: `python -m pytest -q`
Expected: zero failures; report any existing warnings/skips accurately.

- [ ] **Step 6: Start the isolated app and scheduler, then verify health**

Verify `/health` and `/ready` return success; verify port `8006` is bound only on loopback and the scheduler logs its first catalog refresh.

- [ ] **Step 7: Verify the CS-W2120A conversation end to end**

In the customer page, ask as a physical person and verify the cited legal-entity/IP restriction; then identify as an individual entrepreneur and verify the answer mentions the page's VAT statement as an attributed benefit. Ask once without buyer context and verify the general response asks for a product rather than inventing requirements from an unrelated knowledge citation. After discussing a product, report that checkout is failing and verify the reply asks for the displayed error instead of repeating purchase eligibility. Confirm the manager page updates and does not receive routine clarification escalations.

- [ ] **Step 8: Verify recommendation cards and persistence**

Use a fixture or real product with explicitly related products; confirm at most three cards appear, no unlinked product is shown, and the manager transcript sees the same cards. Reload the customer page and verify its conversation and cards restore. In the customer view, also test a frustrated customer message: the reply should briefly recognize the stated inconvenience and move to an available next step without a canned apology or unverified promise.

- [ ] **Step 9: Leave the requested local views available**

Keep the detached app and scheduler processes running and leave exactly one active customer chat page plus one active manager page for this QA instance. Confirm the configured working database was not changed.
