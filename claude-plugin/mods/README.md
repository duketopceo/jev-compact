# mods/ skeleton (inert)

`register.js` is the staged skeleton for the true-replacement tier: a
Claude Code mod hooking `session.compact` and answering `{ messages }`
so retained spans come back verbatim and no summary is written.

It is deliberately not wired in. `hooks/hooks.json` in this plugin
carries only the classic settings hooks, and `ENABLED` in
`register.js` is `false`, so the file changes nothing even if loaded.

Before wiring it, close the unknowns in `../MOD-NOTES.md` (minimum
version, managed-org gating, exact `SessionMessage` shape, precompute
semantics, resume behavior, calling the shell/core from a mod). Wiring,
once verified, is one addition to `hooks/hooks.json`:

```json
{
  "modules": ["./register.js"],
  "hooks": { "...classic hooks stay as they are..." }
}
```

with `register.js` moved or copied beside `hooks.json` (the `modules`
path is relative to `hooks/hooks.json`), then
`claude plugin validate --strict` and a live `/compact` plus
`--resume` test on the oldest supported build.
