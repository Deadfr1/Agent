# Separate Support Screens Design

## Intent

Separate the operator workspace from the customer chat so each has a clear,
focused visual area, using the supplied inbox and chat screenshots as references.

## Approaches

1. **Separate role-specific screens (selected):** `/manager` presents an
   operator inbox with a conversation list and selected transcript;
   `/chat` presents a standalone customer chat. Both continue using the existing
   conversation APIs and database.
2. **One combined workspace:** show both interfaces side by side. This puts
   both roles back into one view and does not meet the request to separate them.
3. **Independent demos:** give each screen isolated conversation data. This
   breaks the existing support flow in which operators handle customer
   conversations.

The user selected separate screens and a simple `/workspace` hub linking to
each one.

## Goals and behavior

- Redesign `/manager` around an operator inbox: navigation rail, conversation
  list, selected conversation, transcript, and reply/actions.
- Redesign `/chat` as an independent customer-facing chat screen.
- Keep `/workspace` as a small entry page with links to `/manager` and `/chat`;
  it must not embed both interfaces.
- Let prototype users open the manager screen and use its APIs without login.
- Provide direct navigation between `/manager` and `/chat`, as well as the
  `/workspace` hub.
- Preserve customer session behavior, APIs, and shared conversation records.
- Keep both screens usable at narrow viewport widths.

## Non-goals and constraints

- No production authentication or deployment hardening; this is an unauthenticated
  prototype and must not be exposed as a public service.
- No new messaging behavior.
- No fake attachment, emoji, or voice controls unless they are functional.
- No frontend dependencies; use the existing FastAPI, Jinja templates,
  JavaScript, and CSS.
- Treat the images as visual references, not pixel-perfect assets.

## Implementation choices

- Update the existing manager, chat, and workspace templates and shared styles.
- Keep interaction logic in the existing browser scripts and maintain the
  current API contracts.
- Remove the manager password form, setting, and API authentication checks.
- Add direct links between the operator and customer screens.
- Add or adjust focused tests for the workspace links and preserved standalone
  routes; run the existing relevant and full test suites.
