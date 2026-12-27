---
name: keep-receipts-setup
description: Fine-tune Keep Receipts to this user's own chat history. Use once after install, or when the user asks to tune compaction settings. Inventories local Claude Code / OpenCode / Codex / Hermes / Grok chat stores, runs Keep Receipts locally on copies, and recommends settings from shape statistics only. Transcript content never leaves this machine; live model scoring is opt-in.
---

# Keep Receipts setup: tune to your own chats

You are the user's local agent. Your job is to measure the shape of
their real transcripts and write a config that fits, without exposing
the content. Statistics only in everything you report.

## Hard privacy rules

- Work on copies in a scratch directory; never modify originals.
  Delete the copies when done and say so.
- Never print, quote, or summarize transcript content. Report counts,
  sizes, ratios, timings only.
- No network calls and no model scoring unless the user explicitly
  opts in after you explain what would be sent: redaction-gated
  borderline excerpts only, secret-shaped spans scored locally and
  never sent, fractions of a cent per compaction.
- Never read or print API keys. If live scoring is approved, the key
  comes from the `OPENROUTER_API_KEY` environment variable in-process.

## Steps

1. **Inventory.** Find chat stores for each harness present:
   Claude Code `~/.claude/projects/**/*.jsonl`, OpenCode
   `~/.local/share/opencode/` (SQLite), Codex `~/.codex/sessions/`,
   Hermes `~/.hermes/`, Grok Build session dirs. Per harness report:
   location, format, session count, total size, largest session,
   date range. Absent harness: say so, move on.
2. **Copy** the largest finished session per harness (plus a median
   one if formats differ) into a scratch dir.
3. **Run locally, heuristic only.** For each copy, at budgets
   50/25/10%: spans, tokens, duplicate share, span-size median/p95/max,
   actual output ratio, pinned tokens by source, survival by role
   (user/assistant/tool), quality flags, runtime, redaction-gate
   flag counts. Use the Keep Receipts corpus runner if available.
4. **Recommend settings** from the shape, with reasons:
   - `budget_ratio`: default 0.25; lower if tool output dominates,
     higher if user turns are dense with constraints.
   - `pin_share`: default 0.60 of budget; lower if pin overflow
     demotions fire, higher if user constraints get tombstoned.
   - `narrow_share`: default 0.15 of borderline spans to the model.
   - `model_primary` / `model_fallback`: jev (fastest), liquid
     (best quality), gemini, or perplexity (free). Cost is fractions of
     a cent; pick on quality/latency. No key = heuristic only, still works.
   - `concurrency`: default 8 parallel batches.
   - Never-pin types for this user's harnesses (system/tool wholesale,
     reasoning blocks, duplicated structured payloads).
5. **Ask before live scoring.** Offer one live run on one copy to
   compare model vs heuristic flags and latency, with the spend cap
   stated. Default is no.
6. **Write config** to `~/.config/keep-receipts/config.json (fallback: ~/.config/jev-compact/config.json)` (or the
   path the user prefers) and show them the exact contents:

```json
{
  "budget_ratio": 0.25,
  "pin_share": 0.60,
  "narrow_share": 0.15,
  "model_primary": "jev",
  "model_fallback": "perplexity",
  "concurrency": 8,
  "live_scoring": false
}
```

7. **Report** in plain English: per-harness shape table, what the
   settings mean, quality flags seen during tuning, and what to watch
   after the first real compactions. Delete scratch copies.
