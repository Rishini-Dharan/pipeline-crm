# Pipeline CRM — product context

Assumptions recorded instead of a formal interview (brief: "extravagant and highly
animated UI" for the existing CRM API; existing code/SPEC.md treated as authority).

- **Product:** multi-tenant CRM backend for small agencies (marketing/coaching/clinic
  agencies running many client accounts). Backend M1–M5 live on Render; this UI is
  the operator surface on top of that API.
- **Users:** agency owners/admins/members managing contacts, deals, bookings,
  follow-ups, webhooks, and AI-reviewed inbox/scoring queues.
- **Mode:** Operate (task completion, scanability first). Brand expression lives in
  motion, glow, type, and micro-interactions — not in hiding data.
- **Visual world:** "aurora over ink" — deep ink background, drifting aurora gradient
  mesh with luminous orbs (Hue `luminous-on-gradient`, motion: drift, intensity bold
  per brief), glass panels, Clash Display headlines + Satoshi body + JetBrains Mono
  data. Accents: cyan `#38E1FF`, coral `#FF7A59`, lime `#B8F169`, violet `#9D7BFF`.
- **Principles:** every number animates to its value; every action answers with a
  toast + visible state change; empty states invite the first action; reduced-motion
  users get a calm static twin.
- **Constraints:** single static frontend served by FastAPI at `/app` (no build step);
  same-origin API in production; works from `file://`/localhost via API-base override.
