# Design System Master File — Majelis AI

> **LOGIC:** When building a specific page, check `docs/DESIGN-SYSTEM-WORKSPACE.md` first.
> If it exists, its rules **override** this Master file. Otherwise follow this file.

---

**Project:** Majelis AI  
**Updated:** 2026-11-30 (theme v2)  
**Category:** Developer workspace / local operations console  
**Design Dials:** Variance 4/10 (balanced) | Motion 1/10 (subtle) | Density 7/10 (standard)  
**Reference vocabulary:** Linear-style precision, not a copied theme.

---

## 1. Theme sentence

A lone owner works at a desk in a dim room, scanning a private activity log that must stay readable for hours. Darkness is the native medium. Structure comes from luminance steps and hairlines, not decoration.

## 2. Color tokens

| Role | Value | Variable |
|---|---|---|
| Canvas | `#090a0c` | `--canvas` |
| Panel | `#101215` | `--panel` |
| Surface | `#15181d` | `--surface` |
| Surface 2 | `#1b1f26` | `--surface-2` |
| Surface 3 | `#232831` | `--surface-3` |
| Hairline | `rgba(236,240,247,.07)` | `--line` |
| Hairline strong | `rgba(236,240,247,.13)` | `--line-strong` |
| Text | `#f3f5f7` | `--text` |
| Text 2 | `#c8cfd8` | `--text-2` |
| Text 3 | `#8f98a5` | `--text-3` |
| Text 4 | `#626b78` | `--text-4` |
| Accent | `#6b74d6` | `--accent` |
| Accent soft | `rgba(107,116,214,.14)` | `--accent-soft` |
| OK / Warn / Danger | `#47b98b` / `#d8a13a` / `#e07070` | `--ok` `--warn` `--danger` |

No pure `#000` or `#fff`. Accent appears only on focus, active state, and brand mark. Status colors carry state only.

## 3. Typography

- **UI:** `system-ui, -apple-system, "Segoe UI", Roboto, sans-serif`, feature settings `cv01`/`ss03`.
- **Mono:** `ui-monospace, "Cascadia Mono", Consolas, "Liberation Mono", monospace`.
- No external font import; offline constraint wins over typographic purity.
- Weights: 400 reading, 500/510 UI emphasis, 590 strong. Negative tracking only on large headings (-0.02em to -0.03em).
- Body 13–14px, line-height 1.55–1.65, measure capped around 75ch.

## 4. Spacing and shape

- 4px rhythm: 4 / 8 / 12 / 16 / 24 / 32.
- Radii: 5px controls, 8px inline surfaces, 11px panels.
- Borders are 1px hairlines. No coloured left/right stripes on list items or callouts.
- Panels are quiet surfaces, not stacked cards. Nested cards are disallowed.

## 5. Components

- **Buttons:** ghost by default (transparent + hairline), primary = near-white fill with dark text. Radius 5px. Focus = 2px accent outline, offset 2px.
- **Inputs:** surface fill, strong hairline, accent focus. Labels always visible above the field.
- **List rows:** transparent, hover surface tint, active uses accent-soft background. No side stripe.
- **Pills:** status only, 999px radius, mono text, dot indicator.
- **Modal:** dark scrim `rgba(4,5,7,.82)`, hairline border, focus trap, Escape closes, focus returns to trigger.
- **Messages:** avatar initial + meta line + content surface. Model text rendered as text, never HTML.

## 6. Motion

- Only animate `background-color`, `color`, `border-color`, and opacity. Never animate layout properties.
- Duration ≤160ms, easing `cubic-bezier(.25,1,.5,1)`. No bounce, elastic, or gradient text.
- `prefers-reduced-motion` disables all non-essential motion.

## 7. Anti-patterns (match and refuse)

- Gradient text, glassmorphism used decoratively, hero-metric template, identical card grids.
- Emoji as structural icons; use inline SVG with `aria-hidden`.
- Side-stripe borders, ai-generated filler copy, fake telemetry, seed AI messages.
- CDN fonts or external assets; the app is offline and same-origin.

## 8. Accessibility

- Visible focus on every interactive element, logical tab order matching visual order.
- `aria-live` for messages, `role="status"` for task state, `role="alert"` for errors.
- 44px+ touch targets on small screens, reduced-motion support, language `id`.
