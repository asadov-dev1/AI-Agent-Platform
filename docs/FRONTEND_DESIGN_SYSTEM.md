# Frontend design system

All tokens live in `frontend/src/app/globals.css` under `:root`. The palette is
the original brand palette (near-black surfaces, white text, red accent
`#ea2845`); semantic tokens are derived from it. Do not introduce new hues.

| Group | Tokens |
|---|---|
| Surfaces | `--background`, `--background-secondary`, `--surface`, `--surface-raised`, `--surface-hover` |
| Text | `--foreground`, `--foreground-soft`, `--foreground-muted` |
| Borders | `--border`, `--border-strong`, `--border-hover` |
| Accent | `--accent`, `--accent-hover`, `--accent-deep`, `--accent-soft`, `--accent-soft-strong`, `--accent-border`, `--accent-ring` |
| Status | `--success`, `--warning`, `--danger`, `--info` and their `-soft` / `-border` variants |
| Type | `--text-xs` … `--text-2xl`, `--font-mono-stack` |
| Spacing | `--space-1` (0.25rem) … `--space-6` (2rem) |
| Controls | `--control-height` (46px), `--control-height-sm` (36px), `--touch-target` (44px) |
| Layout | `--header-height`, `--container-workspace`, radii `--radius-*` |
| Layers | `--z-header`, `--z-drawer`, `--z-skip`, `--z-banner` |

Components: `.button-primary | -secondary | -quiet` (+ `.panel-button-sm`),
`.field-control`, `.panel-page/-card/-row/-stack/-grid/-split/-list`,
`.badge` (tone chosen by `Badge` in `components/ui/panel.tsx`),
`.state-error`, `.empty-state`, `.loading-state`.

Bare `<input>`, `<select>` and `<textarea>` inside the app shell get themed
defaults through a zero-specificity `:where()` rule, so any class overrides them.

Navigation is defined once in `components/layout/nav-config.ts` and rendered
by both the desktop sidebar and the mobile drawer.
