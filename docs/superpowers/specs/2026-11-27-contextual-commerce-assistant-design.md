# Contextual Commerce Assistant Design

## Intent

Make Store Softline support feel conversational and useful while grounding
product eligibility, benefits, and recommendations in current official
product information. Keep customer and manager views open together during local
testing so the user can follow the same conversation from both sides.

## Current behavior

- The agent receives persisted conversation history, but a deterministic
  buyer-eligibility gate checks only the latest message and replaces the model's
  response with a generic fixed answer.
- The YML feed provides catalog facts but not all per-product purchase
  restrictions or benefits. The official CS-W2120A page says it is available
  only to legal entities and individual entrepreneurs, and says 22% VAT can be
  returned.
- The chat renders text and source links, not product cards.
- The customer chat does not restore its transcript after reload or receive
  manager replies until another page action.
- The manager page loads its queue and transcript once; it does not refresh
  while the page remains open.
- The existing grounded-support design disallowed external fetches during a
  customer request. This design revises that constraint for the public,
  allowlisted Store product-page URLs only.

## Goals

- Use full conversation context to resolve buyer type, preferences, and
  previously answered questions. Do not force identical response templates.
- For purchase questions, use the most recent explicit buyer type in the
  conversation. If the context is missing or contradictory, include the
  product-page link and ask a short, natural clarification; do not ask again
  when the customer has already answered.
- Respect explicit product-page conditions. For a known restriction, explain
  the outcome for the customer's stated buyer type; do not infer availability
  for individuals from the feed's `available` flag.
- If buyer type is unknown and relevant to eligibility, include the product
  page link and ask a short, context-aware follow-up about ordering as an
  individual, individual entrepreneur, or legal entity. Do not escalate to a
  manager for this normal clarification.
- If a successfully checked page gives no buyer restriction, use the business
  default that the product can generally be purchased by either category,
  without promising stock, checkout acceptance, or fulfillment. An absent,
  failed, or stale page check is not proof of no restriction.
- For a legal entity or individual entrepreneur, mention applicable benefits
  found on the product page. For CS-W2120A, attribute the wording “22% VAT can
  be returned” to the page; do not present tax treatment as a guaranteed
  outcome.
- Refresh the YML catalog periodically and fetch an official product page
  during a conversation only when its required details are missing or stale.
  Cache extracted details, source URL, and check time for later turns.
- Suggest complementary products only when an official source establishes
  compatibility or a meaningful relationship. Show grounded suggestions as
  product cards in a horizontally scrollable chat carousel. Offer a verified
  eligible alternative if a buyer cannot purchase the originally requested
  product and a suitable alternative is available.
- Keep one local QA app instance connected to an isolated real-data database.
  Keep `/chat` and `/manager` open together, restore and refresh the customer
  transcript, and refresh the manager queue and active transcript without
  discarding unsent text.

## Non-goals

- Crawl every product page during every catalog refresh.
- Infer compatibility from similar names, categories, or model reasoning alone.
- Place orders, guarantee inventory/fulfillment, or guarantee a tax refund.
- Escalate routine eligibility clarification to a manager.
- Expose the local passwordless QA app beyond loopback.

## Approaches

1. **Feed-only with cautious refusals.** Avoids external calls but repeats the
   current failure: product-specific restrictions and benefits are missing.
2. **Live page fetch on every question.** Keeps details fresh but adds latency,
   unnecessary requests, and a hard dependency on the Store site.
3. **Hybrid scheduled catalog plus cached, on-demand detail enrichment
   (selected).** Periodically import the YML feed; fetch a product detail page
   only when a customer question needs data that is absent or past its freshness
   limit. Preserve the last known-good detail if a refresh fails, and disclose
   uncertainty rather than turning a fetch failure into “no restriction.”

For product suggestions, include the smallest useful horizontal carousel in
this phase; show no recommendation unless compatibility/relationship evidence
is present. For unclear buyer type, answer with the relevant conditions and ask
one natural follow-up rather than using a canned response.

## Data and retrieval

- Continue to treat the YML feed as the catalog source for SKU, price,
  availability, and source URL.
- Resolve products by exact SKU/source key first. If a name or description
  matches multiple products, ask which one the customer means instead of
  attaching details or recommendations to an arbitrary match.
- Store detail-page facts under a distinct product-attribute namespace so
  routine feed updates do not overwrite them. Include canonical source URL,
  checked timestamp, buyer restrictions, stated benefits, and any verified
  related/compatible product identifiers.
- Reuse existing product URLs only. Fetch HTTPS URLs from the exact
  `store.softline.ru` host; do not accept a URL supplied directly by the model
  or customer. Validate redirects and apply bounded timeouts and response-size
  limits.
- Use a 24-hour detail-page freshness limit. On a product-detail question, use
  cached details while fresh. If absent or stale, fetch and parse the
  allowlisted product page, then cache the extracted facts. Keep the last
  known-good facts if retrieval fails and mark them stale.
- Extract only explicit statements from the product page; preserve the
  supporting source URL and text for each restriction, benefit, or product
  relationship. Do not treat a page fetch failure or lack of parsed text as a
  statement that the product has no restrictions.
- If a page is unavailable and there is no fresh cache, share its known product
  link and explain briefly that current terms could not be verified. Do not
  state buyer eligibility or escalate routinely. If only stale evidence is
  available, identify it as last checked on its stored date.
- Run an idempotent YML import on a configurable schedule (default every six
  hours for the local QA workflow). Keep scheduled work outside a multi-worker
  web-process startup path.
- Return compact typed evidence with source links and freshness to the model.
  Recommendations must reference retrieved product IDs and cite the source
  establishing their relationship. Do not infer technical compatibility from
  text similarity or category alone.
- Keep customer history in the existing conversation store and pass relevant
  history to the model. Remove the hard-coded eligibility response override;
  enforce grounding through structured evidence and system instructions, not
  a fixed answer string.
- Normal missing buyer context is not a manager handoff. Reserve manager
  escalation for retrieval/system failures, explicit requests for a person, or
  actions that require approval.

## Chat and manager experience

- Extend the chat API response with a bounded list of product-card data in
  addition to text and citations. Persist these cards with the agent message so
  customer history and manager review show the same suggestions. Render safe
  product links, product title, source-backed price/availability, and a short
  evidence-based reason for each suggestion. Limit the response to three cards;
  omit unavailable fields rather than filling them with guesses.
- Render the cards as an accessible horizontal carousel that can be scrolled
  with touch, keyboard, and standard browser controls.
- Add a cookie-bound current-conversation history endpoint. Restore messages
  when the customer page loads and poll for manager replies every three
  seconds. Do not lose or replace unsent customer text.
- Poll the manager queue and selected conversation every three seconds while
  the page is open. Do not overwrite text typed into the manager reply field.
- Start one local app server bound to `127.0.0.1:8006`, using the isolated
  `real-data-ui-live.sqlite` QA copy, and open one customer page and one
  manager page against that server. Both views must show the same conversation.

## Validation and acceptance

- A physical-person question about CS-W2120A receives a clear, polite
  explanation that its page restricts purchase to legal entities and
  individual entrepreneurs, with the product-page link and no routine
  manager escalation.
- When the buyer states they are an individual entrepreneur or legal entity,
  the answer confirms the page's stated eligibility and mentions the VAT
  statement with attribution and without guaranteeing tax treatment.
- When buyer type is missing for a restricted product, the agent includes the
  product link and asks a concise, contextual follow-up. If the conversation
  already establishes buyer type, it does not ask again.
- When buyer type is missing but the checked page has no stated restriction,
  answer according to the approved default, include the product link, and ask
  the buyer type naturally as part of the purchase conversation.
- A checked product page with no stated buyer restriction is handled according
  to the approved default; a missing, stale, or failed page fetch is not treated
  as proof that no restriction exists.
- A page fetch failure does not erase the last known-good detail. Stale facts
  are clearly attributed and dated, and are not presented as freshly verified.
- Recommendations are shown only with source-confirmed product relationships;
  unrelated products do not appear in the carousel. The carousel shows at most
  three cards with only available source-backed fields.
- The manager transcript shows the same persisted product cards as the customer
  chat. Reloading the customer page restores the transcript and its cards.
- Manager view reflects new customer messages and agent replies without a
  manual reload and preserves unsent manager text.
- The complete test suite passes, and both local pages work against the isolated
  QA database without changing the configured working database.
