# Product Search and Manager Attention Implementation Plan

> **For agentic workers:** Use `superpowers:executing-plans` to implement this plan task-by-task. Keep the existing user changes intact.

**Goal:** Improve product answers with a catalog-first search fallback to official Store Softline pages, and make manager handoffs noticeable and readable.

**Architecture:** Keep `search_products` as the fast local lookup. Add a bounded live Store search and page-evidence path that the orchestrator invokes when local results are missing or insufficient, and keep source/host checks in the existing product-details module. Update the manager queue to distinguish attention and closed statuses, show one in-app alert for a newly pending handoff, and preserve the current chat until the manager chooses the alerted conversation.

**Tech Stack:** Python, FastAPI, SQLAlchemy, httpx, Pydantic, vanilla JavaScript/CSS, pytest.

**Spec:** [2026-11-28-product-search-and-manager-attention-design.md](../specs/2026-11-28-product-search-and-manager-attention-design.md)

## Global Constraints

- Search only HTTPS pages on the exact `store.softline.ru` host.
- Do not fetch a URL supplied by the model or customer.
- Validate redirects and retain existing time, response-size, and freshness limits.
- Distinguish a completed empty search from an incomplete search or failed page fetch.
- A catalog miss is not proof that a product is absent from the Store.
- Do not infer price, availability, certification, license terms, or compatibility from product names alone.
- Do not switch an active manager conversation automatically.
- Preserve unrelated and pre-existing workspace changes; do not stage or commit them.

## Review Focus

- Empty catalog and Store search results: stay honest that the product was not verified; do not present a database miss as definitive absence. Test in the agent fallback tests.
- External or redirecting Store search links: reject non-Store hosts. Test in the live-search parser tests.
- Ambiguous product results: ask the customer to choose rather than attach facts to an arbitrary product. Test in the agent retrieval tests.
- Missing Kaspersky configuration and unsupported FSTEC claims: ask only relevant missing questions and never claim certification without page evidence. Test in the agent tests.
- Repeated queue polling and an already selected conversation: notify once per new `manager_review` transition and do not steal the active chat. Verify in manager browser tests.

---

### Task 1: Add bounded official Store search evidence

**Files:**
- Modify: `app/agent/evidence.py`
- Modify: `app/ingest/product_details.py`
- Test: `tests/test_product_details.py`

**Interfaces:**
- Produces `StoreSearchEvidence` with `title: str`, `source_url: str`, `text: str`, and `checked_at: datetime`.
- Produces `StoreSearchResponse` with `status: Literal["complete", "incomplete"]` and `results: list[StoreSearchEvidence]`.
- Produces `async def search_store_products(query: str, *, client: httpx.AsyncClient | None = None, limit: int = 3) -> StoreSearchResponse`.

- [ ] **Step 1: Add failing search/parser tests**

Add focused tests that:
- Parse a Store search result and retrieve bounded product-page text with its canonical URL and check time.
- Return `status="complete"` and no results for a successful empty search.
- Return `status="incomplete"` for a failed search request or product-page fetch.
- Reject a result URL or redirect outside `store.softline.ru`.
- Enforce the result limit.

- [ ] **Step 2: Run the targeted tests and confirm they fail**

Run: `python -m pytest tests/test_product_details.py -q`
Expected: new tests fail because Store search evidence and retrieval do not exist.

- [ ] **Step 3: Implement Store search using existing page-fetch safeguards**

Use the official site's public search form/action rather than a guessed query parameter. Reuse `canonical_store_product_url` and the existing bounded fetch behavior; do not create a second fetch path with weaker redirect or size validation. Extract a concise, bounded text payload from each matching product page.

- [ ] **Step 4: Run the targeted tests**

Run: `python -m pytest tests/test_product_details.py -q`
Expected: PASS, including host and redirect rejection.

### Task 2: Use Store fallback and ask useful product questions

**Files:**
- Modify: `app/agent/orchestrator.py`
- Test: `tests/test_agent.py`

**Interfaces:**
- Consumes `search_store_products(...)` from Task 1.
- Keep the new live evidence source-linked and bounded when passing it to the model and persisting citations.

- [ ] **Step 1: Add failing orchestrator tests**

Add tests proving that:
- An empty local catalog triggers Store search before the agent says a product was not found.
- AnyDesk answers use matching page evidence for questions about the product's terms, or state the exact missing fact instead of returning the generic catalog-miss reply.
- A Kaspersky/FSTEC request checks Store evidence before any negative claim; absent quantity, term, or license type prompts one relevant follow-up without repeating information already given.
- Incomplete Store search is reported as unverified, not as a completed “not found.”
- Multiple live candidates cause a clarification, and unsupported certification/price claims are rejected.

- [ ] **Step 2: Run the targeted tests and confirm they fail**

Run: `python -m pytest tests/test_agent.py -q`
Expected: new tests fail because local misses do not trigger Store search and the Kaspersky shortcut does not use live evidence.

- [ ] **Step 3: Implement catalog-first fallback**

Invoke live search once when catalog evidence is absent or does not answer the product question. Preserve current catalog pricing behavior when the exact configuration is supported; otherwise use live evidence or ask only for a missing selection detail. Do not retry repeatedly within one turn.

- [ ] **Step 4: Run the agent tests**

Run: `python -m pytest tests/test_agent.py -q`
Expected: PASS; existing grounded-answer, price, and clarification tests remain green.

### Task 3: Make manager attention and transcripts clear

**Files:**
- Modify: `app/static/manager.js`
- Modify: `app/static/style.css`
- Modify: `app/templates/manager.html`
- Test: Manager browser behavior with mocked manager API responses; no database writes.

**Interfaces:**
- Consume existing conversation `id` and `status` values from `/api/manager/conversations`.
- Notification action opens the exact conversation through the existing `loadConversation(id)` function.

- [ ] **Step 1: Add failing manager behavior checks**

Use `runPlaywrightCode` against a manager page with mocked queue/detail API responses. Verify that attention-needed and closed items lack distinct labels/classes; a transition to `manager_review` produces no in-page notification; and the transcript's customer message has low contrast. Keep one different conversation selected and verify the fixture can detect any unintended switch.

- [ ] **Step 2: Run available focused checks and confirm the new behavior is absent**

Run: `python -m pytest tests/test_manager_routes.py -q`
Expected: existing route tests pass. The mocked browser checks from Step 1 reproduce the missing status distinction, notification, and contrast behavior.

- [ ] **Step 3: Implement status styling and one-time notification**

Use separate status styling for `manager_review` and `closed`, keep the selected-row indicator distinct, and render an accessible in-page alert. Notify only when a conversation newly enters `manager_review` after the initial queue snapshot; show existing pending items through their row styling without a burst of alerts on reload.

- [ ] **Step 4: Fix transcript contrast and verify the UI**

Set a dark readable foreground and a distinct light background for customer messages in the manager transcript. Re-run the mocked browser checks: a transition to `manager_review` alerts once, clicking opens the correct conversation, repeated polling does not repeat the alert, the selected conversation remains unchanged until the click, and customer/agent text is readable.

### Task 4: Run regression checks and review the diff

**Files:** All files changed by Tasks 1–3.

- [ ] **Step 1: Run focused backend regression tests**

Run: `python -m pytest tests/test_agent.py tests/test_product_details.py tests/test_manager_routes.py -q`
Expected: PASS.

- [ ] **Step 2: Review only the feature diff**

Confirm all live URLs are host-validated, no unrelated user changes were staged or reverted, and the final responses and manager states match the approved spec.

**Workspace note:** The repository already contains extensive uncommitted user changes. Leave implementation changes in the worktree and do not create a commit unless the user asks.
