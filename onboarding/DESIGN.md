# Onboarding fine-tune: design note (2026-12-26)

Luke's idea: when a user installs Keep Receipts, their local agent
(Claude Code / OpenCode / etc.) reads their old chats to fine-tune
the setup for them, or we give them a prompt to paste that does it.

## Why tune at all

Tonight's corpus run proved transcript shape varies hard by harness
and by user: Claude JSONL with injected-context attachments, OpenCode
SQLite with self-duplicating tool output, span sizes from 31-token
median to 95k-token giants. Defaults (25% budget, 60% pin share, 15%
scorer band) now hit budget on all five harnesses, but the right
budget/pin/model settings for a tool-heavy user differ from a
constraint-heavy one. Tuning on their own history is the difference
between "works" and "noticeably useful."

## Option A: built-in auto-tune command

`Keep Receipts tune` ships in the binary/shell: inventory, copy, run
heuristic locally, write config, print report.

Pros: deterministic, testable, one command, no agent needed, privacy
story is code we control. Cons: we must maintain parsers for every
harness format and every schema generation (OpenCode already has
two); a stats report from a CLI is dry; no judgment about which
tradeoffs this user cares about.

## Option B: paste-a-prompt / skill for their agent

Ship `onboarding/SKILL.md` (staged beside this note). The user's own
agent runs it: inventories stores, copies, runs jev locally, explains
tradeoffs in conversation, asks before any live scoring, writes
config.

Pros: the agent already has filesystem access, judgment, and the
user's trust; it adapts to harness formats we haven't seen; the
explanation is conversational, which is how users actually decide;
zero new parser maintenance for us beyond the corpus runner.
Cons: nondeterministic; a careless agent could quote transcript
content (mitigated by hard rules in the skill: copies, stats only,
delete after, opt-in live); quality depends on their model.

## Recommendation: B primary, A as the deterministic core it calls

Ship the skill as the front door. Under it, keep the corpus runner
as a boring deterministic tool the skill invokes for numbers, so
measurements are reproducible even if the agent's prose varies.
That is exactly how tonight's corpus run worked and it produced
trustworthy numbers. Auto-tune as a standalone command can come
later for users with no agent; it reuses the same runner.

Privacy line either way: local analysis, statistics only, copies
deleted, live model scoring explicit opt-in with gated excerpts and
secret-shaped spans never sent.

## Config contract

`~/.config/keep-receipts/config.json (fallback: ~/.config/Keep Receipts/config.json)`: budget_ratio, pin_share,
narrow_share, model_primary, model_fallback, concurrency,
live_scoring. Env vars (JEV_MODEL_PRIMARY, JEV_MODEL_FALLBACK,
JEV_CONCURRENCY, OPENROUTER_API_KEY) override config. Wiring the
pipeline to read the config file is the remaining build step; env
config works today.
