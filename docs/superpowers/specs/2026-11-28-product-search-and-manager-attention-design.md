# Product Search and Manager Attention Design

## Intent

Make product support more useful when the local catalog is incomplete, and
make manager handoffs unmistakable and readable. Customers should get answers
grounded in the official Store Softline site instead of premature “not found”
responses; managers should immediately see which conversations need attention.

## Goals

- Search the local catalog first, then search the official Store Softline site
  when the product or needed detail is missing or inconclusive in the catalog.
- Read relevant facts from the matching official product page and identify the
  source. Do not infer price, availability, certification, license terms, or
  compatibility from product names alone.
- Use conversation context when collecting missing product-selection details.
  Ask only focused, relevant follow-ups (for example, license type, endpoints,
  quantity, term, and new license versus renewal for Kaspersky); do not say a
  product is unavailable until both catalog and official-site search fail.
- Color-code manager queue states: manager attention is prominent; closed
  conversations have a separate muted appearance. Distinguish the selected
  conversation from status colors.
- Show an in-app notification for a new conversation requiring manager
  attention. It identifies the conversation and opens that exact chat when
  clicked; it does not forcibly switch away from another active conversation.
- Correct the customer-message contrast in the manager transcript.

## Non-goals

- Searching third-party websites or copying the entire Store catalog into a
  local mirror.
- Placing orders or guaranteeing checkout, inventory, fulfillment, pricing,
  or regulatory certification without explicit current source evidence.
- Browser/OS push notifications or sound alerts.

## Approaches

1. **Prompt-only instructions.** Smallest, but does not ensure the agent
   actually searches when a model response is premature.
2. **Catalog-first with constrained live Store fallback (selected).** Reuse the
   catalog for routine matches and prices, then search the public Store Softline
   site and verify official product pages for missing facts. This addresses
   both coverage and grounding without relying on third-party data.
3. **Full Store-site mirror.** Broad offline search, but adds a separate
   crawling/index freshness system and more operational load than needed.

## Constraints and behavior

- Live search and page fetches are restricted to HTTPS on the exact
  `store.softline.ru` host. User/model-supplied URLs are not fetched. Validate
  redirects and retain existing time, response-size, and freshness limits.
- Search should be bounded and return source-linked product evidence. If
  multiple products match, ask the customer to choose; if a match is exact but
  a purchase-selection parameter is missing, ask for that parameter using
  information already present in the conversation.
- Represent a successful search with no matches separately from an incomplete
  search or failed page fetch. Only a complete empty search can support “not
  found”; an incomplete search must be described as unverified.
- A catalog miss is not proof that a product is absent from the Store. An
  inconclusive Store search or unavailable page must be reported as
  unverified, not as a definitive negative.
- Use an in-page, accessible notification for newly detected
  `manager_review` conversations; do not repeat it on every poll. Clicking it
  opens the corresponding conversation. Highlight attention-needed queue rows
  separately from closed rows, with readable labels in addition to color.
- Keep manager text readable at normal contrast, including customer messages.

## Validation and acceptance

- With the catalog empty or missing relevant details, an official-site search
  can find and cite a matching product page; an unrelated/third-party URL is
  rejected.
- A completed search with no matching products differs from an unavailable or
  partially fetched search; the latter never produces a definitive negative.
- AnyDesk questions use page evidence for the requested terms instead of a
  generic database-miss reply.
- A Kaspersky/FSTEC request searches beyond the local catalog before reporting
  no match, asks only the missing product-selection questions, and never claims
  certification unless the official source supports it.
- The manager queue distinguishes attention-needed and closed conversations;
  one new handoff produces one notification that opens the correct chat.
- The selected row remains clear, the active conversation is not changed by
  polling, and customer message text is legible against its background.
- Existing agent, chat, and manager tests continue to pass.

## Decisions

- The user selected catalog-first retrieval with live fallback limited to the
  official Store Softline site.
- The user requested separate colors for closed conversations and those
  requiring manager attention, plus a popup notification for attention-needed
  conversations.
- Builder's call: use an in-page notification rather than browser/OS
  notifications to avoid permissions and keep the alert tied to its exact
  conversation.
