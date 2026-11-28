# Evidence-Backed Alternatives Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Help customers find a relevant alternative to a restricted product, linking only options whose compatibility, buyer eligibility, and current physical stock are supported by official Store evidence.

**Architecture:** Extend cached product-page details with compatibility and stock evidence, but force a live page refresh for stock decisions. Discover a small candidate set from explicit product relationships and catalog search, verify each candidate before returning cards, and let the existing model phrase grounded replies naturally.

**Tech Stack:** Python, FastAPI, SQLAlchemy, Pydantic, httpx, standard-library HTML parsing, pytest, vanilla JavaScript.

**Spec:** [2026-11-27-evidence-backed-alternatives-design.md](../specs/2026-11-27-evidence-backed-alternatives-design.md)

## Global Constraints

- Continue using the YML catalog and HTTPS Store product pages, with the existing 24-hour detail-cache and source-link requirements.
- The official product page can report physical stock (the live CS-W2120A page reports “В наличии >100 шт.”). Stock is volatile: do not use the 24-hour product-details cache to authorize a recommendation link; refresh the candidate page at recommendation time.
- A page that reports “под заказ”, “нет в наличии”, no clear stock status, or a fetch error does not confirm physical stock and must not produce a product link/card.
- A fresh page with no stated buyer restriction means no restriction was found; it is not a checkout guarantee. Stale or unavailable details leave eligibility unverified.
- Do not describe a related accessory as a replacement unless the source explicitly establishes compatibility/interchangeability.
- If an exact device is known and a candidate is incompatible, exclude it. If compatibility, buyer eligibility, or stock is unknown, say what remains unchecked; ask one focused question or offer manager review. Never attach a link/card for a candidate with unknown stock or compatibility.
- Let the model phrase verified facts naturally; do not force a generic closing line or invent facts absent from evidence.
- Keep candidate discovery bounded; return at most three verified cards.

## Review Focus

- **A cached page says in stock but a live refresh fails:** stale evidence must not authorize a link; test in Task 1 and Task 2.
- **The page says “под заказ” or “нет в наличии”:** do not treat either as physical stock; test in Task 1.
- **The customer's exact device is known but not supported by the candidate:** exclude the candidate even if its name or category looks similar; test in Task 2.
- **The candidate is restricted for the customer's buyer type:** do not return a card; test in Task 2.
- **A page links an accessory or popular product without compatibility evidence:** do not present it as a replacement; test in Task 2.

---

### Task 1: Extract compatibility and live stock evidence

**Files:**
- Modify: `app/agent/evidence.py`
- Modify: `app/ingest/product_details.py`
- Test: `tests/test_product_details.py`

**Interfaces:**
- Add `ProductStockEvidence` with `status: Literal["in_stock", "out_of_stock", "preorder", "unknown"]`, `text: str | None`, `source_url: str`, and `checked_at: datetime`.
- Add `ProductPageDetails.stock_evidence: ProductStockEvidence | None` and `ProductPageDetails.compatibility: list[ProductPageFact]`.
- Give both new `ProductPageDetails` fields backward-compatible defaults so existing persisted detail caches continue to validate.
- Extend `refresh_product_details(session, product_id, *, force_refresh=False, now=None, client=None)`; `force_refresh=True` bypasses the 24-hour cache. A failed forced refresh may return stale details, which callers must not use to confirm stock.

- [ ] **Step 1: Add failing parser tests**

Add tests named:
- `test_parse_product_page_extracts_explicit_in_stock_status_and_text`: “В наличии >100 шт.” yields `in_stock` and preserves the source text and URL.
- `test_parse_product_page_distinguishes_out_of_stock_preorder_and_unknown`: “Нет в наличии” yields `out_of_stock`; “Под заказ” yields `preorder`; absent status yields `unknown`.
- `test_parse_product_page_extracts_explicit_compatibility_evidence`: retain model text from an explicit compatibility section or a clearly labelled product title; do not treat unrelated page text as compatibility.
- `test_force_refresh_bypasses_fresh_product_detail_cache`: a fresh cached page is still fetched when `force_refresh=True`.
- `test_failed_force_refresh_returns_stale_details`: refresh failure is `stale`, not fresh, and preserves the last good cache.

- [ ] **Step 2: Run the tests and verify the missing behavior**

Run: `python -m pytest tests/test_product_details.py -q`
Expected: new evidence fields and forced refresh behavior fail.

- [ ] **Step 3: Implement typed evidence parsing and forced refresh**

Parse explicit stock phrases with negative and preorder cases checked before the positive “В наличии” case. Preserve the matching text and source URL. Extract compatibility only from explicit labels/sections or a clearly labelled title; do not infer it from category or unrelated text.

- [ ] **Step 4: Run product detail tests**

Run: `python -m pytest tests/test_product_details.py -q`
Expected: all product detail, cache, parser, and redirect tests pass.

- [ ] **Step 5: Commit the evidence extraction**

```bash
git add app/agent/evidence.py app/ingest/product_details.py tests/test_product_details.py
git commit -m "feat: capture product stock and compatibility evidence" -m "Co-authored-by: Copilot <223556219+Copilot@users.noreply.github.com>"
```

---

### Task 2: Find and verify alternative candidates

**Files:**
- Modify: `app/agent/evidence.py`
- Modify: `app/agent/tools.py`
- Test: `tests/test_agent.py`

**Interfaces:**
- Add `stock_evidence: ProductStockEvidence` and compatibility evidence to `ProductCardEvidence`; cards returned by the recommendation tool are already verified.
- Add `device_model: str | None = None` to `RecommendProductsArgs`.
- Add `async execute_recommend_products_tool(session, product_id: int, *, buyer_type: Literal["individual", "individual_entrepreneur", "legal_entity"] | None, device_model: str | None = None, limit: int = 3) -> list[ProductCardEvidence]`. A fresh page with no stated buyer restriction follows the existing rule “generally either buyer type”; it is not a checkout guarantee.

- [ ] **Step 1: Add failing candidate-selection tests**

Add focused tests named:
- `test_recommendation_returns_only_fresh_in_stock_compatible_candidate_for_buyer`: include a card only when the candidate page has explicit compatibility or an exact device-model match, has no buyer restriction excluding the customer, and freshly reports “В наличии”.
- `test_recommendation_never_uses_feed_available_as_stock_confirmation`: `available=True` with missing stock-page evidence returns no card.
- `test_recommendation_omits_stale_out_of_stock_preorder_and_fetch_failure`: each status returns no card, including a cached in-stock page after a failed forced refresh.
- `test_recommendation_excludes_candidate_incompatible_with_known_device`: an exact known model mismatch is excluded even when the candidate is source-linked.
- `test_recommendation_excludes_buyer_restricted_candidate`: a page restricting purchase to legal entities and ИП excludes an individual buyer.
- `test_recommendation_ignores_accessory_links_without_compatibility_evidence`: an accessory or popular-products link alone is not an alternative.
- `test_recommendation_does_not_assume_source_compatibility_models_are_customers_device`: a source product's model list alone does not establish which device the customer owns.

- [ ] **Step 2: Run the tests and verify they fail**

Run: `python -m pytest tests/test_agent.py -q`
Expected: current recommendations can return cards based on a related URL without checking candidate stock, buyer eligibility, or exact-device compatibility.

- [ ] **Step 3: Implement bounded candidate discovery and live verification**

Candidate discovery uses only explicit compatibility/interchangeability relationships and a bounded catalog search using the customer's exact device model and source-product terms. Inspect at most five candidates and return at most three cards. Exclude accessory-only relationships. For each candidate, force-refresh its official product page; include it only when the result is fresh, stock is explicitly `in_stock`, the buyer is not excluded by a fresh page restriction, and compatibility is established. If the customer named an exact device, a known mismatch always excludes the candidate. Do not rely on `available=true` for stock.

- [ ] **Step 4: Run focused backend tests**

Run: `python -m pytest tests/test_agent.py tests/test_product_details.py -q`
Expected: verified candidates are returned; unknown, stale, unavailable, incompatible, and buyer-restricted candidates produce no cards.

- [ ] **Step 5: Commit the verified recommendation helper**

```bash
git add app/agent/evidence.py app/agent/tools.py tests/test_agent.py
git commit -m "feat: verify alternative products before recommending" -m "Co-authored-by: Copilot <223556219+Copilot@users.noreply.github.com>"
```

---

### Task 3: Integrate natural replies and both chat views

**Files:**
- Modify: `app/agent/orchestrator.py`
- Modify: `app/static/app.js`
- Modify: `app/static/manager.js`
- Modify: `README.md`
- Test: `tests/test_agent.py`

**Interfaces:**
- Keep deterministic policy and recommendation decisions in structured evidence; use the existing chat model only to phrase the final grounded facts.
- Route `recommend_products` calls in `run_turn` through `execute_recommend_products_tool`, passing buyer type from the latest unambiguous customer context and the exact device model from the model's tool arguments.
- In the restricted-product flow, reuse a known buyer type and device model. If the buyer type conflicts, ask which type applies; if compatibility needs an unknown device model, ask for it once.
- Render `ProductStockEvidence.text` and `ProductStockEvidence.checked_at` on a returned product card; card links remain limited to verified products.

- [ ] **Step 1: Add failing response and card tests**

Add tests named:
- `test_restricted_product_reply_offers_only_verified_alternatives`: a restricted source product can lead to a natural response and a card only from the verified recommendation tool.
- `test_restricted_product_reply_asks_for_missing_device_model_without_guessing`: no unverified product link/card is returned; the question is specific and does not repeat known context.
- `test_recommendation_uses_exact_device_model_from_conversation_without_reasking`: pass the previously stated model to candidate search and do not request it again.
- `test_policy_reply_uses_verified_facts_without_fixed_generic_closing`: the model may phrase the answer naturally but cannot claim checkout, stock, or compatibility that the evidence does not establish.
- Assert product cards carry the fresh stock evidence and that unverified URLs are absent from both text and card data.

- [ ] **Step 2: Run the tests and verify they fail**

Run: `python -m pytest tests/test_agent.py -q`
Expected: the existing early policy return uses fixed text and bypasses alternative verification.

- [ ] **Step 3: Integrate fact-grounded wording and focused follow-ups**

Replace the fixed user-facing policy sentence with structured verified facts passed to the existing model for concise, varied wording. Keep the buyer-eligibility and compatibility decisions deterministic. When the evidence confirms that the current buyer cannot purchase the source item, invoke the verified recommendation helper using a device model already present in the conversation; if one is needed but missing, ask for it instead of guessing. If the buyer type conflicts or is needed but missing, clarify before showing restricted-item alternatives. When data is missing, provide only the relevant limitation and one next step; do not use a generic “any other questions” ending.

- [ ] **Step 4: Show only validated product cards in customer and manager views**

Update both renderers to display the official page's stock evidence and its check time. Do not display a product link unless the backend returned a verified card. Do not describe the YML availability flag as a stock count.

- [ ] **Step 5: Document and run focused verification**

Document that product links require fresh page stock, compatibility, and buyer-eligibility checks; a feed availability flag alone is insufficient.

Run:
- `python -m pytest tests/test_agent.py tests/test_product_details.py -q`
- `node --check app/static/app.js`
- `node --check app/static/manager.js`
- `git diff --check`

Expected: all selected tests and syntax checks pass, and the diff check is clean.

- [ ] **Step 6: Commit the integrated customer experience**

```bash
git add app/agent/orchestrator.py app/static/app.js app/static/manager.js README.md tests/test_agent.py
git commit -m "feat: offer grounded alternatives in support replies" -m "Co-authored-by: Copilot <223556219+Copilot@users.noreply.github.com>"
```

---

## Final QA

- Run the full suite: `python -m pytest -q`.
- On the isolated QA database, verify the live CS-W2120A page parses its HP model text, buyer restriction, and current stock evidence. Do not claim it is an individual-buyer alternative.
- Verify that a candidate with fresh “В наличии” and matching device/eligibility gets a card, while a candidate with “Под заказ”, no stock text, stale details, or a known model mismatch does not.
- Leave the configured working database and existing browser tabs untouched.
