# Onboarding fine-tune: design note

Product goal: when a user installs Keep Receipts, their local agent
(Claude Code, OpenCode, and others) can read their old chats to tune the
setup, or the user can paste a prompt that does it.

## Why tune at all

Transcript shape varies by harness and by user: Claude JSONL with
injected-context attachments, OpenCode SQLite with self-duplicating tool
output, span sizes from tiny turns to very large tool payloads. Defaults
(25% budget, 60% pin share, 15% scorer band) hit budget on the five
harnesses measured in the local corpus, but the right budget, pin, and
model settings differ for tool-heavy and constraint-heavy users. Tuning on
the user's own history makes the defaults fit.

## Option A: built-in auto-tune command

Ship `keep-receipts tune` in the Python shell: inventory, copy, run the
heuristic locally, write config, print a report.

Pros: deterministic, testable, one command, no agent needed, and the
privacy boundary is code we control. Cons: maintain parsers for every
harness format and schema generation, and a stats report is less useful
for explaining tradeoffs.

## Option B: skill for the user's agent

Ship `onboarding/SKILL.md`. The user's own agent inventories stores,
copies sessions to scratch, runs Keep Receipts locally, explains the
tradeoffs, asks before live scoring, and writes config.

Pros: the agent already has filesystem access, judgment, and the user's
trust; it adapts to unseen formats; the explanation is conversational.
Cons: nondeterministic; a careless agent could quote transcript content
(mitigated by hard rules in the skill); quality depends on the model.

## Recommendation

Make the skill the front door and keep the corpus runner as the
deterministic tool it calls. That keeps measurements reproducible while
the agent explains them. A standalone auto-tune command can reuse the same
runner later.

Privacy line either way: local analysis, statistics only, copies deleted,
live model scoring is explicit opt-in with gated excerpts, and
secret-shaped spans are never sent.

## Config contract

`~/.config/keep-receipts/config.json` (legacy fallback:
`~/.config/jev-compact/config.json`). Keys: `budget_ratio`, `pin_share`,
`narrow_share`, `model_primary`, `model_fallback`, `concurrency`,
`global_concurrency`, `live_scoring`. Precedence: CLI flags >
`KEEP_RECEIPTS_*` environment > legacy `JEV_*` environment > config file >
defaults. `keep-receipts config show` reports the effective values and
their sources; `keep-receipts doctor` validates the environment without
creating a store.
