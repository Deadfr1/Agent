# Enforced Product Evidence Guard

## Intent

Prevent unsupported purchase-eligibility and VAT answers when the language
model omits the product-page lookup or retrieves unrelated knowledge.

## Goals

- For a product-specific eligibility or VAT question, ensure the official
  product page is checked before the agent answers.
- Attribute restrictions and VAT statements to the page; never infer
  purchasability from the catalog availability flag.
- Keep responses conversational. If the product is ambiguous or its page is
  unavailable, explain the uncertainty and ask a focused follow-up rather than
  inventing a fact or escalating routinely.
- Communicate calmly and empathetically without canned apologies, flattery, or
  unsupported promises; follow any brief acknowledgement with a real next step.

## Non-goals

- Replace the language model for general support responses.
- Change quote approval, manager escalation for explicit requests, or catalog
  availability semantics.
- Add order-status, payment-refund, delivery-claim, or return-processing
  capabilities that the current application does not provide.

## Approaches

- **Prompt-only:** smallest change, but a live test showed that the model can
  ignore the instruction and answer from unrelated evidence.
- **Orchestrator guard (selected):** require product-detail retrieval for
  eligibility/VAT questions and constrain the final answer to that evidence.
  This preserves natural phrasing while enforcing the source boundary.
- **Fixed templates:** strongest output predictability, but unnecessarily
  rigid for a conversational support agent.

## Behavior

Use the unambiguous product from the current conversation or product search. If
there is no single product, ask which product the customer means. Retrieve its
official page before answering eligibility or VAT questions. Use fresh or stale
page evidence with its source and freshness clearly represented; if details are
unavailable, do not claim that the product is unrestricted or purchasable.
Routine clarification must leave the conversation open.

Keep all persisted conversation messages in chronological order in the model
context. A follow-up may refer to a product established earlier, and a
hypothetical buyer type in the latest question should be answered as a
conditional rather than replacing the customer's previously stated status.
For these targeted product-policy questions, the orchestrator may compose a
short context-aware answer directly from structured page evidence when needed
to prevent unrelated retrieval or unsupported model claims. General support
answers remain model-driven.

Address customers politely as "вы" and use plain language. When a customer
describes frustration or inconvenience, briefly recognize the specific impact
without generic service phrases, then explain an available action or ask one
focused question. Do not repeat apologies, flatter, joke about serious
problems, or ask the customer to calm down. Do not claim to be human; if asked,
identify as an AI agent. Never promise an outcome or offer an action the
application cannot perform, and never request full payment-card data or
one-time security codes.

## Constraints

Keep retrieval in the existing orchestrator and use the existing bounded
product-details fetch/cache. Preserve current citation and manager/customer
transcript behavior. Implement empathy as concise system-prompt guidance, not
hard-coded responses for unrelated order workflows. Add focused regression
tests for omitted detail-tool calls, unrelated knowledge results, and the
response-style contract.
