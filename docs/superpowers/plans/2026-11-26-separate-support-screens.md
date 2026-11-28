# Separate Support Screens Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Give operators and customers separate, familiar-looking support screens while keeping their conversations connected.

**Architecture:** Keep `/manager` and `/chat` as standalone pages using the existing APIs and scripts. Turn `/workspace` into a small link hub, not a composition of embedded pages.

**Tech Stack:** FastAPI, Jinja2, vanilla JavaScript, CSS, pytest.

**Spec:** `docs/superpowers/specs/2026-11-26-separate-support-screens-design.md`

## Global Constraints

- Keep the manager prototype unauthenticated: no password field or auth setting, and manager APIs work without credentials.
- Preserve customer session behavior, APIs, and shared conversation records.
- No production authentication; do not expose this prototype as a public service.
- No new messaging behavior.
- No fake attachment, emoji, or voice controls unless they are functional.
- No frontend dependencies; use the existing FastAPI, Jinja templates, JavaScript, and CSS.
- Treat the images as visual references, not pixel-perfect assets.

## Review Focus

- `/workspace` must link to both standalone screens and must not embed either in an iframe (Task 1).
- Manager page and APIs must work without credentials, and manager/chat screens must have direct links to each other (Tasks 2 and 3).
- An empty queue and an unselected conversation must have clear states without breaking the reply flow (Task 2).
- Customer message submission and existing session behavior must remain functional (Task 3).
- At narrow widths, the manager inbox and customer chat must remain readable without horizontal overflow (Tasks 2 and 3; verify in browser).

---

### Task 1: Replace the combined workspace with a link hub

**Files:**
- Modify: `app/templates/workspace.html`
- Modify: `app/static/style.css`
- Test: `tests/test_workspace_routes.py`

**Interfaces:**
- Consumes: Existing `GET /workspace`, `GET /manager`, and `GET /chat` routes.
- Produces: A `/workspace` page with ordinary links to `/manager` and `/chat`; the two pages remain directly accessible.

- [x] **Step 1: Update the route test** to assert the two links, assert that the response contains no iframe, and assert that `/manager` and `/chat` still return 200.
- [x] **Step 2: Run `python -m pytest tests/test_workspace_routes.py -q`** and confirm the iframe assertion fails against the current workspace.
- [x] **Step 3: Replace the iframe layout** in `app/templates/workspace.html` with a minimal, responsive page linking to the operator and customer screens; remove workspace-only iframe styles.
- [x] **Step 4: Run `python -m pytest tests/test_workspace_routes.py -q`** and confirm all route and hub assertions pass.

### Task 2: Present `/manager` as an operator inbox

**Files:**
- Modify: `app/config.py`
- Modify: `app/routes.py`
- Modify: `app/templates/manager.html`
- Modify: `app/static/manager.js`
- Modify: `app/static/style.css`
- Modify: `README.md`
- Test: `tests/test_manager_routes.py`

**Interfaces:**
- Consumes: Existing manager API and its queue, transcript, takeover, reply, and close actions.
- Produces: A responsive operator layout with an inbox list and selected-conversation view; manager UI and APIs open without credentials and link directly to `/chat`.

- [x] **Step 1: Add focused assertions** that the manager page has no password field, links to `/chat`, and allows unauthenticated queue, takeover, reply, and close requests.
- [x] **Step 2: Run `python -m pytest tests/test_manager_routes.py -q`** and confirm the no-password and unauthenticated-action assertions fail before implementation.
- [x] **Step 3: Remove manager password/auth settings and `require_manager`**; make manager routes unauthenticated and document that this prototype must not be exposed publicly.
- [x] **Step 4: Update `manager.html` and `manager.js`** to show the inbox immediately, load the queue without a login form, add navigation to `/chat`, and preserve clear empty/unselected and selected-conversation states.
- [x] **Step 5: Update manager-specific CSS** to give the inbox a narrow list column and the transcript/reply area the primary space; stack these regions on narrow screens.
- [x] **Step 6: Run `python -m pytest tests/test_manager_routes.py -q`** and confirm both new assertions and existing manager behavior tests pass.

### Task 3: Present `/chat` as a standalone customer chat

**Files:**
- Modify: `app/templates/chat.html`
- Modify: `app/static/style.css`
- Test: `tests/test_chat_routes.py`

**Interfaces:**
- Consumes: Existing `/api/chat` request/response behavior and the current chat script.
- Produces: A standalone customer chat layout with a clear header, scrollable message area, distinct customer/agent bubbles, and a reply form.

- [x] **Step 1: Add focused assertions** that `/chat` renders its header, live message region, and reply form while retaining the existing chat endpoint checks.
- [x] **Step 2: Run `python -m pytest tests/test_chat_routes.py -q`** and confirm the new layout assertions fail before implementation.
- [x] **Step 3: Update `chat.html`** with semantic chat header, transcript, and composer regions, add a direct link to `/manager`, and retain the existing element IDs used by `app.js`.
- [x] **Step 4: Update chat-specific CSS** to match the supplied light-background and contrasting-bubble reference, keep the composer usable at narrow widths, and constrain long message text to the viewport.
- [x] **Step 5: Run `python -m pytest tests/test_chat_routes.py tests/test_workspace_routes.py tests/test_manager_routes.py -q`** and confirm all focused tests pass.
- [x] **Step 6: Verify both standalone pages and the link hub in a browser** at desktop and narrow viewport widths; send a customer message and confirm it remains available to the manager queue.
- [x] **Step 7: Run `python -m pytest -q`** and confirm the complete test suite passes.
