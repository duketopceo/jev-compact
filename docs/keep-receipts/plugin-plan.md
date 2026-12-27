# Keep Receipts plugin plan: every harness

Researched 2026-12-27 against official docs where available.
Fidelity tiers, honestly labeled:

- **Replacement**: plugin output is what the session resumes from;
  the built-in summarizer does not run (or its call is skipped).
- **Augment**: built-in summarizer still runs; we capture before and
  reinject receipts after. Restore via MCP.
- **Capture only**: we can observe compaction and record receipts;
  reinjection is indirect or next-turn.
- **MCP/skill only**: no compaction surface; restore tool + skill.

Every harness except Aider supports MCP, so the restore server
(`mcp_restore/`) is the portable floor everywhere.

## Roadmap order (fidelity x effort x Luke's actual usage)

| # | Harness | Tier | Hook surface | Transcript | Install | Effort |
|---|---------|------|--------------|------------|---------|--------|
| 1 | Claude Code | Replacement (mods) + Augment (hooks, staged) | Mod `session.compact` middleware; hooks `PreCompact`/`PostCompact`/`SessionStart(compact)` | JSONL `~/.claude/projects/<slug>/<id>.jsonl` | Plugin marketplace, `--plugin-dir` | Hooks done (draft); mods: medium, type shape in `mods/types/claude-code.d.ts` unverified, org-guard caveat |
| 2 | OpenCode | Replacement (V2), Augment (V1) | V2 `ctx.session.hook("compaction")`, set `event.result` to skip model call; V1 `experimental.session.compacting` edits prompt/context only | SQLite `~/.local/share/opencode/opencode.db` | `.opencode/plugins/`, npm via `opencode.jsonc` | Medium; V1 adapter exists, V2 is the real one |
| 3 | Pi | Replacement | `session_before_compact` returns `{compaction:{summary,firstKeptEntryId,tokensBefore}}` or `{cancel:true}`; `ctx.compact()` trigger; `pi.appendEntry` persists receipt state in-session | JSONL tree `~/.pi/agent/sessions/` by cwd | `pi install npm:<pkg>`/`git:`, drop-in `~/.pi/agent/extensions/*.ts` | Small-medium; cleanest summary-shaped surface |
| 4 | Hermes | Replacement (slot) | Context-engine slot: `compress(messages)->list` arbitrary message list, `should_compress()`, engine-owned tools, stable `message_uid` | SQLite `~/.hermes/state.db`, `sessions/*.jsonl` | `hermes plugins install owner/repo`, activate `context.engine` in config | Medium; best technical fit, smaller user base |
| 5 | Codex | Augment (veto+reinject) | `PreCompact`/`PostCompact` (`continue:false` stops), `SessionStart` `source:"compact"` + `additionalContext` reinjects | Rollout JSONL `~/.codex/sessions/YYYY/MM/DD/` (format explicitly unstable) | Plugin marketplace, hooks need hash trust | Small; adapter exists |
| 6 | Devin | Capture (+indirect reinject) | `PreCompact` (usage only), `PostCompaction` (summary; injection semantics unverified) | Cloud; CLI ATIF JSON + `sessions.db` | Marketplace, `devin plugins install`, `.devin/hooks.v1.json` | Small-medium; reinject at next `UserPromptSubmit`/`SessionStart` |
| 7 | Grok Build (TUI) | Capture only | `PreCompact`/`PostCompact` passive; reads Claude Code plugins/hooks | `~/.grok/sessions/<cwd>/<id>/` JSONL + checkpoints | `grok plugin install`, `./.grok/plugins/` | Small; reuse Claude hook shapes |
| 8 | Grok Build Agents Window (ex-Cursor) | Capture only | `preCompact` observational, cannot block/modify, no post hook | `~/.cursor/projects/<slug>/agent-transcripts/` JSONL (tool outputs excluded) | Marketplace, `.cursor-plugin/plugin.json` | Small; weak transcript, receipts from capture only |
| 9 | Gemini CLI | Capture only | `PreCompress` advisory/async, cannot block/modify, no post hook | `~/.gemini/tmp/<hash>/chats/` JSONL | `gemini extensions install`, `gemini-extension.json` | Small |
| 10 | Grok Bot | MCP/skill only | No plugin hooks; Agent SDK `summary` event observe-only | Cloud only | Connect apps / custom MCP | Small; restore MCP + skill |
| 11 | Aider | None | No hooks/plugins/MCP; internal summarization | `.aider.chat.history.md` in repo | Config only | File-tail workaround only; skip |

Notes that change prior assumptions: OpenCode V1 is augment, not
replacement (V2 is); Cursor was renamed Grok Build desktop
(2026-11-30, secondary source, `.cursor/` paths retained), so Cursor
and Grok Build are one roadmap item with two surfaces; Pi is a true
replacement surface and jumps the queue ahead of capture-only
harnesses; Hermes' engine slot is the only arbitrary-message-list
surface, everything else replacement-shaped is summary-string plus
verbatim tail, so scored spans embed in the summary text and
structured receipts ride in metadata/details.

Unverified, verify before building each: Claude mod `session.compact`
exact types and org-guard distribution; Pi official compaction docs
(research used repo issue + fork mirror); Devin `PostCompaction`
injection; Grok TUI SessionStart injection; Codex `compact_prompt`.

## Kurultai integration (Luke's agent brain)

Kurultai (duketopceo/kurultai): Rust, SQLite FTS5 + sqlite-vec,
indexes local notes/chats/JSON, CLI/HTTP/MCP (`search`, `cite`,
`remember`, `recall`, ontology tools), frontmatter typed edges at
index time, optional `POST /ingest`. Design from 2026-12-26 stands:
**receipts sync, verbatim never does.**

- **Schema**: typed collection `context_tombstone`, one record per
  receipt: `receipt_id`, `project`, `session_id`, `kind`,
  `token_count`, `content_hash`, `sensitivity`, `created_at`,
  `superseded_by`, one-line `summary`, `restore` pointer. Indexed
  for search: summary text (FTS5 + embeddings), kind, project,
  session, timestamps, quality-flag types when present.
- **Sync, file first**: `shell/kurultai_export.py` (staged, tested)
  writes one frontmatter markdown file per receipt under
  `<export>/context_tombstone/<receipt_id>.md`; point kurultai's
  indexer at that folder. Idempotent by receipt id. Later: HTTP
  `POST /ingest` or MCP `remember`, once the ingest schema is
  verified against the live daemon. No writes to Luke's live
  kurultai from this repo; exporter is local files only.
- **Privacy**: receipts are one-line summaries, already
  redaction-aware. Sensitivity-gated receipts export with a
  placeholder summary, never receipt text. Verbatim spans, secrets,
  and full transcripts never sync. Project scoping matches the
  store's project isolation.
- **Restore flow**: kurultai search hit -> `receipt_id` ->
  Keep Receipts MCP `restore` -> verbatim span, budgeted. Two hops,
  brain holds the index, store holds the text.
- **Onboarding**: the fine-tune skill can optionally read kurultai
  (search for user preferences/conventions) to seed budget, pin, and
  model choices, with the same stats-only, opt-in rules.
- **Roadmap slot**: after Claude/OpenCode plugins (receipts need a
  producer in daily use first), before capture-only harnesses.
  Exporter is staged now because it is small and testable.

Verify before wiring live sync: kurultai ingest payload schema,
typed-collection registration (ontology promote vs frontmatter
`type:`), and whether embeddings run over frontmatter fields or
body only.

## Proposed issues (not filed; Luke's call)

1. Claude Code mods replacement spike: fetch `claude-code.d.ts`,
   prove `session.compact` short-circuit, check org-guard limits.
2. OpenCode V2 compaction hook adapter.
3. Pi extension: `session_before_compact` replacement + restore tool.
4. Hermes context-engine plugin.
5. Codex adapter hardening: hash-trust UX, unstable rollout format.
6. Devin/Grok/Gemini capture adapters (one issue each).
7. Grok Bot restore MCP + skill listing.
8. Kurultai live sync: verify ingest schema, wire exporter to daemon.
9. Real-data recall ground truth (planted needles in real chats).
10. Release dry run on all matrix legs; publish first draft release.
