# Light and dark themes ship together

V1 shipped light only and deferred dark with "tokens ready, UI later"; the canvas now holds 22 light/dark frame pairs with identical structure, so the redesign ships both themes as first-class: one semantic token set, the dark palette switched by `@media (prefers-color-scheme: dark)`, and no per-component theme branches. A user-facing toggle is deliberately deferred — no frame shows one — and a `.dark` class stays the hook for that future override without touching tokens.

## Considered Options

- Ship dark later: rejected because every screen in the redesign is reviewed in both grounds; porting later re-opens every component and every state.
- Ship a theme toggle now: rejected as unrequested UI; system preference covers the common case.
- Set the class from an inline `<head>` script before first paint: rejected because production ships a CSP without inline scripts (`infra/Caddyfile`); a class-based activation would need a hash or an infra change for a flash CSS already prevents.
