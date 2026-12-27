# Keep Receipts

[![M8ven Trust Index](https://m8ven.ai/badge/mcp/duketopceo/jev-compact)](https://m8ven.ai/mcp/duketopceo/jev-compact)

> Compaction that keeps the receipts.

Context compaction for agent harnesses: a decision model scores each
transcript span against the conversation's moving highlight, keeps what
still matters verbatim, and tombstones the rest with a one-line receipt —
restorable on demand. Formerly jev-compact; the Python package import
name (`jev_compact`) and legacy `JEV_*` env vars still work.

## Stack

- Python 3.11+ (stdlib only — no runtime deps)
- Blood native retention core (`blood/compact_core`, Blood pinned
  0.0.23, pre-alpha) with 12/12 upstream parity — see
  `blood/PARITY-STATUS.md`
- Python security shell (`shell/`): segmentation, redaction gate,
  BM25 narrowing, parallel decision-model scoring (8-way), quality
  flags. Python owns keys, network, and redaction; the Blood binary
  never sees a key.
- Decision models via OpenRouter: Jev 1.16 primary (fastest),
  Perplexity Decider fallback (free); Liquid d1.3 and Gemini
  Decision 2 selectable. Heuristic scorer works offline with no key.
- MCP restore server (`mcp_restore/`, plus the shipped
  `mcp/restore_server.py`) for tombstone rehydration
- Harness adapters (`adapters/`): Claude Code, Codex, OpenCode;
  Claude Code plugin draft in `claude-plugin/` (augment tier)
- Onboarding setup skill (`onboarding/SKILL.md`): your local agent
  inventories your chat stores and tunes settings from shape
  statistics only

## How it works

Summarization compaction mangles the exact things agents need — code,
errors, paths, diffs. Keep Receipts is a **retention filter**, not a
summarizer:

1. **Segment** the transcript into spans (user turn, assistant block,
   tool call+result). Giant spans split before scoring.
2. **Highlight** the moving topic — last user intent + last assistant
   action + active files.
3. **Score** borderline spans on two axes (`relevance_to_current`,
   `load_bearing`) with a decision model, or the built-in heuristic
   with zero keys. Obvious keeps/drops are decided locally; the model
   band is capped at ~15% of spans.
4. **Knapsack** under a token budget: top spans kept verbatim, mid
   band tombstoned (one-line receipt), tail dropped. Pinned
   load-bearing spans are capped at 60% of budget so the budget
   actually holds. Full transcript stays on disk.
5. **Restore** any tombstoned span through the MCP server when the
   conversation swings back. Quality flags surface judgment calls
   (demoted pins, tombstoned constraints, model/heuristic
   disagreement) outside the metrics.

## Local Setup

```bash
git clone https://github.com/duketopceo/jev-compact
cd jev-compact
pip install -e .

# optional — heuristic scorer needs no key
cp .env.example .env

keep-receipts compact --transcript session.jsonl --budget 8000
# legacy name still works: jev-compact compact ...

python -m pytest tests/
python3 -m unittest discover -s shell/tests
python3 -m unittest discover -s mcp_restore/tests
python3 -m unittest discover -s eval/tests
```

Config: `~/.config/keep-receipts/config.json` (legacy
`~/.config/jev-compact/config.json` read as fallback). Env:
`KEEP_RECEIPTS_MODEL_PRIMARY`, `KEEP_RECEIPTS_MODEL_FALLBACK`,
`KEEP_RECEIPTS_CONCURRENCY`, `OPENROUTER_API_KEY`; legacy `JEV_*`
names still honored.

## Evidence

Reports in `docs/keep-receipts/`: upstream parity 12/12, real-corpus
budget adherence across Claude Code / OpenCode / Codex / Grok /
Hermes (ask 25%, get ~26%), 15-model decision benchmark, parallel
dispatch + quality flags + onboarding design.

## Known behaviors

**`--budget` is a target, not a hard cap** in the legacy CLI path.
The shell pipeline enforces budget adherence via the pin cap.

**`restore --store` takes the parent directory.** Pass
`.jev-compact`, not the session subdirectory.

## Docs

- `docs/design.md` — algorithm spec, scoring axes, adapter contract
- `blood/README.md` — Blood core build and parity claim boundary
- `shell/README.md` — security shell modules
- `onboarding/DESIGN.md` — fine-tune setup design
- `packaging/README.md` — mise install contract (no release yet)
