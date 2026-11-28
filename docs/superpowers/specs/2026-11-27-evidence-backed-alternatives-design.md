# Evidence-Backed Alternatives and Natural Support Replies

## Intent

Help customers reach their shopping goal when a specific product is restricted, without making unsupported claims. Answers should sound like a helpful support conversation rather than a fixed policy template.

## Goals

- Use the buyer type and device/model already present in the conversation; ask only for missing information that changes the recommendation.
- Suggest an alternative only when there is a concrete evidence-based relationship: an explicit compatibility/interchangeability link, or a match in the candidate's compatibility section for the customer's exact device/model. If the relationship is plausible but the exact model is unknown, it may be named only as an unconfirmed option, followed by a focused question; do not claim compatibility.
- Check the candidate's buyer restrictions separately from ordinary catalog availability. Treat unknown or stale eligibility as unverified, not as permission.
- Attach a product link/card only when compatibility, buyer eligibility, and physical stock are confirmed. Verify stock from a fresh check of the official Store product page at recommendation time; the YML `available=true` flag is not proof of stock. If the page says out of stock, lacks a clear stock status, or cannot be refreshed, omit the link/card.
- Report price and the feed's availability flag only when present. Do not equate that flag with stock, checkout acceptance, or fulfillment.
- Use the model to phrase concise, varied replies from verified facts. Keep product eligibility and compatibility decisions grounded in structured evidence; omit generic closing lines unless they offer a relevant next step.

## Non-goals

- Guaranteeing checkout success, delivery, or tax treatment.
- Treating similar names, categories, or the source product's compatibility list alone as proof that an alternative fits the customer's device.
- Crawling the full catalog or changing unrelated support flows.

## Constraints and evidence rules

- Continue using the YML catalog and HTTPS Store product pages, with the existing 24-hour detail-cache and source-link requirements.
- The official product page can report physical stock (the live CS-W2120A page reports “В наличии >100 шт.”). Stock is volatile: do not use the 24-hour product-details cache to authorize a recommendation link; refresh the candidate page at recommendation time.
- A page that reports “под заказ”, “нет в наличии”, no clear stock status, or a fetch error does not confirm physical stock and must not produce a product link/card.
- A fresh page with no stated buyer restriction means no restriction was found; it is not a checkout guarantee. Stale or unavailable details leave eligibility unverified.
- Do not describe a related accessory as a replacement unless the source explicitly establishes compatibility/interchangeability.
- If an exact device is known and a candidate is incompatible, exclude it. If compatibility, buyer eligibility, or stock is unknown, say what remains unchecked; ask one focused question or offer manager review. Never attach a link/card for a candidate with unknown stock or compatibility.

## Approaches

1. **Evidence-first matching (selected):** discover a bounded set of candidates from explicit product relationships and catalog search, verify compatibility against the source relationship or the customer's exact device model, and refresh each candidate's official page to check buyer restrictions and physical stock before linking it. A logically related but unverified option may be mentioned without a link and with a clear qualification. Let the language model phrase the verified facts naturally.
2. **Use only current linked products:** safest and smallest, but the live CS-W2120A page's links resolve to categories rather than catalog products, so it often cannot help customers find a replacement.
3. **Recommend semantic lookalikes:** offers more candidates, but names and categories do not establish compatibility and would risk misleading customers.

Approach 1 best balances usefulness with the requirement not to guess. Candidate discovery remains bounded; missing evidence leads to clarification, not a speculative recommendation.

## Acceptance checks

- A restricted product for an individual triggers an alternative search without implying the whole store is restricted.
- A product card/link is shown only when compatibility, buyer eligibility, and fresh official-page stock evidence meet the evidence rules; a feed availability flag alone is insufficient.
- “В наличии” from a fresh page may authorize the link; “под заказ”, “нет в наличии”, missing status, or refresh failure must not.
- If a related option has not yet been checked against the customer's exact model, it can only be mentioned as unconfirmed and without a link; a known mismatch is excluded.
- A previously stated device model is reused; an unknown model is requested once when needed.
- Unknown price, availability, compatibility, or eligibility is stated as unknown, never invented.
- Replies remain concise and natural, with no forced generic closing or repeated question.
