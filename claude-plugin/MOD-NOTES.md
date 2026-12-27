# Claude Code mods: session.compact assessment

Researched Dec 26, 2026 against the official mods docs and the type
declarations they point to, plus community mods that already replace
compaction this way. Verdict: documented enough to stage an inert
skeleton (`mods/register.js`, not wired into `hooks/hooks.json`), not
documented enough to ship a replacement. Everything marked UNVERIFIED
below must be checked against the type declarations for the exact
Claude Code build being targeted, and with `claude plugin validate`
plus a live compaction, before the skeleton is enabled.

## What is documented

- A mod is a plugin with a hooks module: `.claude-plugin/plugin.json`,
  `hooks/hooks.json` holding `"modules": ["./register.js"]` (it can
  also hold classic settings hooks under `hooks`), and a JS/TS entry
  exporting `register(on, options)`. No Node or bundler needed; Claude
  Code loads `.js`/`.ts` directly. Imports only from inside the plugin
  directory, plus the bare `claude-code` types import.
- Each hook receives `($, e, next)`: the mods API, the event, and the
  next handler. `next(e)` passes the event down the chain to other mods
  and finally Claude Code's own behavior, and resolves to the result.
  Returning an object answers the event without calling `next`.
- `session.compact` fires when the conversation is about to compact:
  `/compact`, the auto-compact threshold, a plugin calling
  `$.session.compact(...)`, or ahead of time (`precompute`). Input type
  `SessionCompactInput`, result `SessionCompactResult`.
- The event carries `messages` (the transcript in `$.session.messages()`
  shape, each message carrying the engine's `handle`), `trigger`,
  optional `agentId` (set for a subagent/fork transcript, absent for the
  main conversation), and optional `instructions` (text after
  `/compact`, or a plugin's). `trigger` and `agentId` are pinned:
  changing them in a `next({...e})` rewrite fails the hook.
- Answering `{ messages }` replaces the compaction: the returned
  transcript is what the session keeps, and the summarizer never runs.
  A message handed back unchanged keeps its `handle` and is kept whole;
  a rebuilt message (from `role`, `text`, tool blocks, no handle) is
  read as new. Answering `{ skip: reason }` leaves the conversation as
  it is; on `precompute` the engine computes and keeps nothing.
  Community mods (Fast JEV Compaction, JEV Auto Compact, claude-jev,
  jev-context) use exactly this to keep scored rows verbatim with no
  summary, falling back to `next(e)` on any doubt. That is the true
  replacement tier this project wants.
- `$.session.compact({ instructions })` starts a compaction between
  turns; it rejects while a turn runs. In SDK/headless hosts it may be
  refused and mods fall back to running `/compact` as a command.
- Limits: a hook's own execution time is capped (10s before v2.1.339,
  40s from v2.1.339, not counting time inside `next` or most mods API
  calls); `$.process.run` defaults to a 30s timeout, 10 minutes max,
  4 MiB stdout/stderr each; `$.fs.read`/`$.fs.write` cap at 4 MiB per
  file. Answering `{ messages }` records no `usage` for the compaction,
  so outside scoring cost must be counted by the mod itself.
- Mods run with the user's permissions, in the CLI, Desktop Code tab,
  and VS Code extension. Managed settings can stop user-installed mods
  (`allowManagedModsOnly` on the built-in guard); classic hooks, skills,
  and MCP servers are unaffected by that switch.

## Exact unknowns

### Minimum version and gating

- Official docs: use Claude Code v2.1.287 or later for mods;
  `CLAUDE_CODE_ENABLE_FUNCTION_HOOKS` was the early-access gate and is
  ignored from v2.1.287 (setting it to 0 does not disable mods); the
  admin page says mods are on by default from v2.1.286.
- Conflicting community claims for `session.compact` specifically: one
  changelog mirror says the event was added in 2.1.267; claude-jev and
  jev-context require 2.1.278+ with the env flag; one gist says 2.1.316
  is where mods can hook `session.compact`. UNVERIFIED which floor is
  real for returning `{ messages }` (vs merely observing). Pin the
  floor by testing on the oldest build we claim to support.
- UNVERIFIED: whether a user-installed mod's `session.compact` hook
  runs at all under organization-managed Claude Code. One mod's README
  says compaction events pass over user-installed plugins there and
  `claude plugin validate` says so. If true, the classic-hooks augment
  tier is the only path in managed installs, which is another reason
  both tiers ship.
- UNVERIFIED: tier/ordering interaction when several mods hook
  `session.compact`, and whether our hook can rely on running before
  or after another compaction mod.

### Return shape

- `{ messages }` / `{ skip: reason }` is documented in the type
  declarations as mirrored by community references, but the full
  `SessionMessage` shape is UNVERIFIED here: required fields on a
  synthetic message (community examples use
  `{ role: 'user', text, toolUses: [] }`), how `toolResults` pair with
  `toolUses` when a kept call's result is tombstoned, whether a
  synthetic tombstone-receipt message survives as-is, and what happens
  to messages with neither text nor tool blocks.
- UNVERIFIED: resume behavior. A filed issue (anthropics/claude-code
  #96485, against 2.1.280) reports a transcript returned from
  `session.compact` is honored in-process but ignored after `--resume`,
  silently replaying full pre-compaction history, while
  `next({...e, messages})` survives resume. Current status unknown.
  This is a ship blocker for the replacement tier until reproduced or
  confirmed fixed on a named build: a compaction that undoes itself on
  resume is worse than a summary.
- UNVERIFIED: `tokensAfter` and other result fields when answering
  `{ messages }` (absent on precompute; possibly absent whenever core
  did not run), and whether PostCompact classic hooks and
  SessionStart(compact) still fire, with what `compact_summary`, when a
  mod answers instead of core. The classic tier's bookkeeping assumes
  they do; verify.
- UNVERIFIED: size limits on returned messages (count, total chars),
  and failure mode if the answer is larger than the input or empty.

### Precompute trigger

- `trigger: 'precompute'` is an ahead-of-time compaction computation.
  Community practice splits: return `{ skip }` (engine keeps nothing,
  real compaction later runs the hook again) or `next(e)` (let core
  precompute its summary). UNVERIFIED: when precompute fires (idle?
  threshold proximity? cache warmth?), how often, whether a skipped
  precompute is retried, and whether answering `{ messages }` on
  precompute is cached and reused for the real compaction or discarded.
  For Keep Receipts, precompute is exactly where incremental pre-scoring
  wants to run, so its timing decides whether the warm-latency claim
  is reachable through mods. Default in the skeleton: skip, marked
  UNVERIFIED, behind the disabled flag.

### Calling the core from a mod

- UNVERIFIED: how a mod locates files inside its own plugin (is there a
  plugin-root path API, or must paths be relative to cwd?), which is
  required to invoke the Blood `compact-core` binary or the Python
  shell via `$.process.run`, and whether `$.process.run` time counts
  against the hook's own-time cap.
- UNVERIFIED: `$.session.redact` shape and guarantees. The transcript
  must be redacted before any of it leaves the machine for scoring;
  the Python shell owns that gate in the current architecture, so the
  mod should hand spans to the shell, never call a model API itself.
- UNVERIFIED: durable state for tombstone receipts from inside a mod
  (`$.store` semantics, size limits, per-session keying) vs writing
  through `$.fs.write` to the same state dir the classic hooks and MCP
  server use. One store, shared by all three, is the design goal.
- Known gap, filed upstream (anthropics/claude-code #120661):
  `$.session.compact` takes only `{ instructions }`, no signal or
  timeout, so a stalled compaction a plugin started cannot be ended by
  the plugin. Our own trigger path must live with that or avoid
  self-triggering until it lands.

## Sources

- Official: code.claude.com/docs/en/plugins/mods/overview,
  .../mods/create, .../mods/reference, .../mods/events,
  .../mods/admin.md; type declarations at
  github.com/anthropics/claude-code/blob/main/mods/types/claude-code.d.ts
  (the reference page says the GitHub copy may describe a newer or
  older build than the one running; use the copy Claude Code writes
  into the mod directory for the target build).
- Community pattern write-up: modsmith.helms.ai/docs/knowledge/
  community/sessions/replace-compaction-summary (cites 2.1.337 types).
- Community mods read as prior art only: Fast JEV Compaction, JEV Auto
  Compact, 0x7067/claude-jev, JayDoubleu/cc-mod-jev (jev-context),
  xuio/claude-self-compact, ivbala1/warm-compact.
- Issues: anthropics/claude-code #96485 (resume), #120661 (no
  signal/timeout on $.session.compact).
