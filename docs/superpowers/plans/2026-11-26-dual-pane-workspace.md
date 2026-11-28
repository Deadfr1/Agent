# Dual-Pane Workspace Implementation Plan

> Superseded by `2026-11-26-separate-support-screens.md`; do not execute this combined-workspace plan.

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a desktop workspace with the independent manager UI on the left and customer chat on the right, matching the provided reference.

**Architecture:** Add a `/workspace` page that composes the existing `/manager` and `/chat` surfaces in separate same-origin frames. Keep their APIs and conversation ownership separate. Add a password form to the manager surface so its browser requests can authenticate to the existing HTTP Basic endpoints.

**Tech Stack:** FastAPI, Jinja2, existing vanilla JavaScript and CSS; no new dependencies.

**Spec:** `docs/superpowers/specs/2026-11-26-support-agent-workspace-design.md`

## Global Constraints

- Keep manager and customer panels independent; do not mirror messages or share a conversation ID across panels.
- Keep `/manager` and `/chat` usable as standalone pages.
- Preserve manager HTTP Basic authentication and the customer's own chat session.
- Use the existing FastAPI, Jinja templates, static assets, and browser APIs; add no frontend dependency.
- At narrow widths, stack the panels vertically without horizontal overflow.

## Review Focus

- A narrow viewport must stack frames and remain navigable — verify in a narrow browser viewport in Task 1.
- A missing or incorrect manager password must not show a false successful login — verify 401 feedback in the Task 1 browser check.
- A valid manager password must load the queue and allow manager actions — verify against the existing protected API in the Task 1 browser check.
- Both frames must remain independently interactive — verify a customer message and manager queue interaction in Task 1.
- Direct `/manager` and `/chat` navigation must remain available — assert both existing routes still return 200 in Task 1.

---

### Task 1: Add independent dual-pane workspace

**Files:**
- Create: `app/templates/workspace.html`
- Modify: `app/routes.py`
- Modify: `app/templates/manager.html`
- Modify: `app/static/manager.js`
- Modify: `app/static/style.css`
- Test: `tests/test_workspace_routes.py`

**Interfaces:**
- Consumes: `GET /manager`, `GET /chat`, existing manager API endpoints using HTTP Basic, and existing customer chat API using its own cookie.
- Produces: `GET /workspace` and a manager login form that authenticates browser calls without changing API auth semantics.

- [ ] **Step 1: Write a failing route test** asserting `/workspace` returns 200 with labeled manager and customer frames, and standalone `/manager` and `/chat` still return 200.
- [ ] **Step 2: Run `python -m pytest tests/test_workspace_routes.py -q`** and confirm the workspace route is missing.
- [ ] **Step 3: Add `GET /workspace` and `workspace.html`** with two independently embedded panels: manager left, customer right.
- [ ] **Step 4: Add responsive workspace styles** that show both panels side by side on desktop and stack them on narrow screens.
- [ ] **Step 5: Add a password form to `manager.html` and authenticate `manager.js` API requests** with an in-memory HTTP Basic header; display an explicit error on 401 and never persist the password.
- [ ] **Step 6: Run `python -m pytest tests/test_workspace_routes.py tests/test_manager_routes.py tests/test_chat_routes.py -q`** and confirm all pass.
- [ ] **Step 7: Validate in the browser** at desktop and narrow widths; confirm incorrect/correct manager password behavior, manager queue loading, and customer message submission.
- [ ] **Step 8: Run `python -m pytest -q`** and confirm the complete suite passes.
- [ ] **Step 9: Commit the workspace and focused tests** with message `feat: add dual-pane support workspace`.
