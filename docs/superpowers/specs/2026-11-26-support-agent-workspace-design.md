# Dual-pane workspace design

> Superseded by `2026-11-26-separate-support-screens-design.md`; the current prototype uses separate pages and a link hub.

## Intent

Provide a single demo screen that visually presents the manager workspace on the
left and an independent customer chat on the right, matching the supplied
reference. This is for easier side-by-side demonstration, not for mirroring one
conversation.

## Approaches

1. **Independent panels (selected):** compose the existing manager and customer
   pages side by side. Keep their current APIs, authentication, and separate
   conversation sessions. This matches the requested separation and avoids
   coupling the two user roles.
2. **Shared conversation:** link the manager and customer panels to one
   conversation and synchronize messages. More realistic for agent training,
   but the user chose independent panels.
3. **Keep separate routes only:** no combined view. Least work but does not
   provide the requested layout.

## Goals and behavior

- Add a `/workspace` page with manager tools on the left and customer chat on
  the right.
- Keep `/manager` and `/chat` usable as standalone pages.
- Preserve manager HTTP Basic authentication and the customer's own chat
  session; do not mirror messages or share a conversation ID across panels.
- On narrow screens, stack the panels vertically rather than forcing horizontal
  overflow.

## Non-goals and constraints

- No live synchronization between panels, shared transcript, new messaging API,
  or changes to manager/customer permissions.
- Reuse the current FastAPI, Jinja templates, static assets, and browser APIs;
  add no frontend dependency.
- The manager side continues to require the configured demo password.

## Builder choices

- Add a small workspace template and scoped layout styles; reuse the current
  manager and chat surfaces rather than duplicating their UI logic.
- Keep side-by-side layout at desktop widths and switch to a vertical stack at
  a narrow breakpoint.
