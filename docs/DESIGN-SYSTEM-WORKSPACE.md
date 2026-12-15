# Workspace Page Overrides — Majelis AI

> **PROJECT:** Majelis AI
> **Updated:** 2026-11-30 (theme v2)
> **Page:** `/` three-column chat workspace

> ⚠️ Rules here override `docs/DESIGN-SYSTEM-MASTER.md`.

---

## Layout

- Top bar spans all columns, 56px tall: brand, active room, provider pills, settings, owner chip, logout.
- Three columns: rooms 240px / chat flexible / member-memory rail 264px, 10px gaps.
- At ≤1180px side columns narrow; at ≤900px columns stack (rooms become horizontal chips, chat ≥62vh, right rail becomes two-column grid); at ≤620px single column with wrapped top bar.
- No max-width container on the workspace; chat text measures ~75ch naturally.

## Page-specific rules

- Empty room shows a dashed empty state with an actionable instruction, never fake messages.
- Provider state is visible in the top bar and as an actionable banner when Muse or Gemini is inactive.
- Task panel shows the latest task state, step chips, error text, and cancel/retry actions.
- Seat names and room names are inline-editable; the pencil icon appears on hover/focus.
- Composer includes a visible label, examples, character counter, inline error, and `aria-busy` while sending.
- Memory sections are explicitly labeled "owner context, not instruction or permission".

## Do not

- Do not turn seats into avatars with fake online status.
- Do not hide provider failure behind a generic toast.
- Do not render model output as HTML.
- Do not add decorative gradients, blurred panels, or coloured side stripes.

## Verification

Screenshots from the real running app are stored in `data/workspace-v2.png` and `data/login-v2.png`.
