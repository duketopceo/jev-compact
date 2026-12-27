# Corpus indexing test: all harnesses on omarchy-max, 2026-12-26

Statistics only; no transcript content. Copies were made on
omarchy-max under `~/tmp/jev-corpus-20261226/copies/`, run there, and
deleted after. Originals untouched. Heuristic runs offline; live runs
used the existing OpenRouter key from OmaSeal in-process on that
machine (never printed/copied), borderline excerpts only, full-text
redaction gate in the request builder. Total live spend $0.043
(synthetic probe + Claude + OpenCode at 25%), cap was $1.

## Live call test (interim finding, done first on reprioritize)

- First attempt failed HTTP 400: staging wire shape was assumed and
  wrong (`questions` as array). Real OpenRouter Decisions shape:
  `{model, state, questions: {key: {type, instructions, criteria}}}`,
  answers keyed by question key, score = weighted criteria index.
  `shell/scorer.py` build_request/parse_response rewritten to match;
  tests updated.
- Synthetic 3-span probe, `google/gemini-decision-2`: OK, 0.29 s.
  Scores sane: constraint span rel 0.89/load 0.86, heartbeat log
  0.02/0.03, traceback 0.92/0.84.
- Live corpus (25% budget, fixed pipeline): Claude 378 excerpts,
  222,389 input tokens billed, $0.0222, wall 6.6 s; OpenCode 332
  excerpts, 202,645 input tokens, $0.0203, wall 6.1 s. Input tokens
  are ~4.4x excerpt tokens because each span carries two question
  instructions and the highlight repeats per batch of 50. Cost per
  1M transcript tokens at 25% budget: ~$0.021. Latency is the real
  price: ~6 s vs 0.7 s heuristic.
- Live vs heuristic survival at 25%: OpenCode user-turn survival
  0.21 -> 0.26, assistant 0.44 -> 0.48, pins 142 -> 4 (model almost
  never pins; heuristic over-pins). Claude user survival 0.53 ->
  0.48, assistant 0.12 -> 0.07: on Claude the model kept *less*
  prose than heuristic. Budget adherence identical (0.255 both).
  Recall quality vs ground truth still unmeasured on real data;
  survival-by-role is a proxy, not recall.

## Store survey (omarchy-max)

| Harness | Store | Format | Sessions | Total | Largest | Median |
|---|---|---|---|---|---|---|
| Claude Code | ~/.claude/projects/<proj>/ | JSONL per session + subagent files | 56 main + 3,042 subagent | 5.57 GB | 604 MB main | 4.0 MB main |
| Codex | ~/.codex/sessions/YYYY/MM/DD/ | rollout JSONL, mostly .zst | 387 | 249 MB | 37.6 MB zst | 195 KB |
| OpenCode | ~/.local/share/opencode/opencode.db | SQLite, JSON in data columns, 2 schema generations | 466 v2 + 204 legacy | 1.01 GB DB | 25.0 MB payload | 180 KB payload |
| Hermes | ~/.hermes/state.db | SQLite sessions/messages | 8 | 1.7 MB | 102 KB payload | near-empty |
| Grok Build | ~/.grok/sessions/<cwd>/<id>/ | per-session dir, chat_history.jsonl + logs | 69 | 137 MB | 3.1 MB chat (41 MB dir) | 106 KB chat |

Dates Aug 29 - Dec 25, 2026. All finished-looking; nothing modified
Dec 26-27. OpenCode DB also holds credential/account tables: treat
copies as sensitive. Codex also has thread_history/state SQLite
projections. Grok dir is mostly terminal logs (50 MB) and recap
requests (30 MB), not chat.

## Claude vs OpenCode: basically the same?

No. Same *shape of problem*, different storage and different junk.

- Storage: Claude = append-only JSONL files, one per session, plus
  thousands of subagent JSONLs. OpenCode = one SQLite DB, sessions
  as rows, messages/parts as JSON blobs, two schema generations
  coexisting (legacy message/part tables stop Oct 26; v2
  session_message/session_part after).
- Span shapes (largest sessions): Claude Dec 17-19: 2,374 spans,
  1.00M tokens, median span 31 tok, p95 1,968, max 95,343 (a queued
  command attachment). OpenCode largest: 962 spans, 1.06M tokens,
  median 70, p95 7,380, max 12,803. OpenCode spans are fewer and
  much fatter: tool output arrives as a few huge state.content
  blobs. Claude spans are many and small, median 31 tokens.
- Token mix: Claude tool 72%, user 17%, system/attachments 9%,
  assistant 2%. OpenCode tool 98%, assistant 1%, user ~0%. OpenCode
  user turns are tiny; the transcript is almost pure tool output.
- Injected context: Claude carries it as attachment lines
  (hook_success x1017, deferred_tools_delta, prompt_snapshot,
  skill_listing, instructions: ~5 MB of the 28 MB file) plus
  api-request blobs (506 lines, skipped). OpenCode carries it in
  system/synthetic messages (915 + 442 across DB) and duplicates
  tool output in state.structured (12.0 MB) alongside state.content
  (11.2 MB) in the largest session: index content, skip structured.
- Duplication: Claude duplicate-token share 8.8%, OpenCode 6.6%,
  Codex 14.7%, Grok/Hermes <0.4%.
- Reasoning: Claude thinking blocks (407 in session, skipped),
  OpenCode reasoning content items (582, skipped), Codex reasoning
  encrypted (1,225, skipped). None should be indexed verbatim.
- Verdict: one indexing rule set serves both (split, dedupe, pin
  cap, never-pin system/tool wholesale), but adapters are separate
  and must stay separate: Claude adapter walks JSONL line/block/
  attachment types; OpenCode adapter queries SQLite v2 tables,
  reads type/seq columns, extracts content items, ignores
  state.structured and session_part duplicates.

## Before/after budget adherence (output ratio at 50/25/10%)

| Transcript | Spans/tokens | Legacy | Fixed |
|---|---|---|---|
| Claude Dec 17-19 | 2,374 / 1.00M | .759/.752/.752 | .508/.256/.102 |
| Claude median | 517 / 132k | .753/.736/.736 | .511/.257/.103 |
| Claude subagent median | 138 / 49k | .774/.571/.571 | .509/.257/.103 |
| OpenCode largest | 962 / 1.06M | .746/.738/.732 | .507/.255/.104 |
| Codex largest | 3,239 / 1.06M | .509/.392/.391 | .509/.258/.105 |
| Codex median | 19 / 37k | 1.001 x3 | .505/.254/.103 |
| Grok largest | 970 / 204k | .514/.350/.331 | .515/.260/.102 |
| Grok median | 3 / 26k | 1.039 x3 | .500/.248/.104 |
| Hermes largest | 75 / 23k | .509/.256/.176 | .509/.260/.106 |

Fixed overshoot at 25% is 0.4-0.8% of tokens (header + tombstone
receipts), reported in the receipt instead of silent. Scorer band
15.0% of borderline everywhere (legacy 23-49%). Wall time fixed
25%: 0.7-0.75 s per ~1M-token transcript heuristic.

Store/restore at 25% (batched): Claude 3,460 tombstones in 250 ms
(was 65 s for 1,467), Codex 3,945 in 365 ms, OpenCode 2,439 in
248 ms, Grok 927 in 69 ms, Hermes 68 in 6 ms. Restore sample 10/10
each, ~0.2 ms.

Redaction gate full-text flagged spans: Claude 248/2,374, Codex
420/3,239, Grok 114/970, OpenCode 73/962, Hermes 1/75. Mostly
hashes/IDs; zero known key shapes in the earlier deep scan.

## Indexing rules implemented (staging tree, tests green)

1. Split before scoring (`shell/split.py`): spans >512 tokens split
   at paragraphs/lines/sentences, exact slices, byte-identical
   reassembly, parent identity in meta. A keyword now pins a
   paragraph, not a 95k-token attachment.
2. Pin budget (`shell/pins.py`): pinned tokens capped at 60% of
   budget minus tail; lowest-relevance pins demote to load 0.79 and
   compete. Demotions reported by pin source. "Never-drop" is now
   demotable; demoted spans tombstone with restore, never vanish.
3. BM25 narrowing (`shell/bm25.py`): ident markers never exempt
   alone; scorer band hard-capped at target share; local load
   recalibrated and capped at 0.79 (local decision never pins).
4. Batched store (`store_many`, one transaction, all-or-nothing)
   + pipeline store step with parent-part summary prefix.
5. Full-text redaction gate: sensitivity classified on whole span,
   private key anywhere withholds excerpt.
6. `run_pipeline_spans` adapter entry + `legacy=True` before/after
   mode. Eval arms use the same helpers; needle IDs remapped via
   parent meta.

Tests: shell 39, MCP 10, eval 5, parity 12/12. Eval loss: jev
recall 0.954/0.894/0.543/0.461 at 50/25/10/5% (was
0.954/0.894/0.542/0.465), recoverable 1.0 everywhere, narrowed
25% recall 0.883 (was 0.894, -1.1pt is the band-cap cost),
successive rounds 0.894/0.810/0.426 (was 0.894/0.812/0.428).

## What to index / skip / split / never pin, per harness

- Index: user turns, assistant text, tool call+result text,
  Claude queued_command attachments (they are user intent), Codex
  compacted summaries as system spans, OpenCode compaction messages.
- Skip (count only): thinking/reasoning blocks (all harnesses),
  images, Claude api-request blobs and hook metadata, Codex
  token_count/world_state/event duplicates, OpenCode
  state.structured + session_part duplicates, Grok terminal logs /
  recap requests / events (chat_history only), Hermes request dumps.
- Split: anything >512 tokens; in practice Claude attachments,
  OpenCode tool state.content, Codex developer/system messages,
  Grok first user turn (system+context, up to 22k).
- Never pin wholesale: system/injected spans, tool spans, anything
  >512 tokens pre-split. Pins only from explicit user constraint,
  unresolved error, or decision model, and always under the cap.
- Dedupe key: content hash + kind (current). Sub-span dedupe now
  catches repeated injected blocks inside differing parents.
- Tombstone receipt: first line + parent/part/char-range prefix;
  store indexes project/session/kind/sensitivity/created_at.
  Missing: parent_id/part columns in store schema (phase 2),
  content-hash upsert so re-compaction reuses tombstone IDs.

## Still broken / not done

- No ground-truth recall on real transcripts; survival-by-role only.
- Live latency ~6 s per 1M tokens at 25% (batch 50, sequential).
  Parallel batches + shorter question instructions are the lever;
  question overhead is 4.4x excerpt tokens billed.
- Claude largest main session (604 MB) not run; adapter is
  streaming but core input JSON would be huge. Needs chunked core
  calls or a span cap for pathological sessions.
- OpenCode legacy schema (pre-Oct 26 sessions) adapter not built;
  v2 only. Codex compacted/world_state spans not extracted.
- Store schema parent columns + ID upsert spec'd, not built.
- Summarization comparison arm still pending.

## How a user installs and sets this up (plain English)

Today: they don't, not yet. No release exists. The staged plan:

1. Install: `mise use -g github:duketopceo/jev-compact` once a
   release is cut. That downloads a tarball with a `Keep Receipts`
   wrapper, the Blood `Keep Receipts-core` binary, and the Python
   shell. Needs python3 on PATH. Blockers: Blood CI install per
   platform, cross-build proof (macOS/Windows/arm64), shell entry
   point layout.
2. Key: set `OPENROUTER_API_KEY` in the environment (Luke's setup:
   OmaSeal, injected per-command by his shell functions; the key is
   never exported stray). No key = heuristic offline mode, still
   works. The Blood binary never sees the key; only the Python
   shell does, and excerpts pass the redaction gate before sending.
3. Claude Code: plugin (`/plugin marketplace add
   duketopceo/jev-compact`, then install) adds fail-open
   PreCompact/PostCompact/SessionStart hooks plus a restore MCP
   server and a skill. Honest tier: augment, not replacement;
   Claude's built-in summarizer still runs. True replacement needs
   the mods `session.compact` surface, skeleton staged inert.
   Gap: .mcp.json still points at a placeholder restore server.
4. OpenCode/other harnesses: no plugin yet. The corpus adapters in
   `tools/corpus_run.py` prove parsing; a real integration needs
   OpenCode's compaction hook wired to `run_pipeline_spans`.
5. What runs where: segmentation, splitting, dedupe, redaction,
   BM25 narrowing, pin cap, Blood retention, tombstone store all
   local. Only borderline excerpts (~15% of spans, gated) go to
   Gemini Decision 2. Everything dropped is restorable locally via
   MCP search/restore.
