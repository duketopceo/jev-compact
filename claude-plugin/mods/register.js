// jev-compact mod skeleton: session.compact replacement tier.
//
// STAGED AND INERT. This file is not wired into hooks/hooks.json, and
// ENABLED is false, so even if wired it would pass every compaction
// through to Claude Code's own summarizer via next(e).
//
// Read ../MOD-NOTES.md before enabling anything. The return shape
// ({ messages } / { skip }) is documented in the mods type declarations
// and used by community compaction mods, but the exact SessionMessage
// shape, the minimum Claude Code version, managed-org gating, and
// resume behavior are UNVERIFIED for this project. Do not fabricate
// the missing pieces; verify against the types for the target build.
//
// Design intent once verified:
//   1. On session.compact (main conversation, not precompute), hand the
//      spans to the Python shell (redaction + scoring keys live there,
//      never in this file and never in the Blood binary), which runs
//      the Blood compact-core for keep/tombstone/drop decisions.
//   2. Return { messages }: kept messages handed back unchanged so
//      their engine handle survives, plus one synthetic user message
//      carrying the tombstone receipt index pointer for restore.
//   3. On any doubt (shell missing, timeout, malformed answer, saving
//      too small), return next(e) so the built-in summary runs.
//      Fail-open, always: a compaction mod must never strand a session
//      with an unshrunk or corrupted context.

const ENABLED = false; // TODO: flip only after MOD-NOTES.md unknowns close.

export function register(on) {
  on('session.compact', async ($, e, next) => {
    if (!ENABLED) return next(e);

    // Subagent/fork transcripts compact on their own; leave them to core
    // until per-agent tombstone stores are designed. agentId is pinned:
    // never rewrite it.
    if (e.agentId !== undefined) return next(e);

    // UNVERIFIED precompute semantics (see MOD-NOTES.md): community mods
    // either skip (engine computes and keeps nothing; the real compaction
    // re-runs this hook) or pass through. Skipping avoids paying for a
    // summary we intend to replace, but if precompute is where warm
    // pre-scoring should happen, this branch becomes the scoring trigger
    // instead. Decide from observed behavior on a named build.
    if (e.trigger === 'precompute') {
      return { skip: 'jev-compact: no precompute' };
    }

    try {
      const answer = await compactViaShell($, e);
      if (!answer) return next(e);
      return answer; // { messages: [...] }
    } catch {
      return next(e);
    }
  });
}

// TODO(unverified): implement once the unknowns in MOD-NOTES.md close.
// Expected shape, to be confirmed against the target build's types:
//
//   async function compactViaShell($, e) {
//     // Locate the shell/core inside the plugin: plugin-root path API
//     // is UNVERIFIED. $.process.run caps: 30s default timeout, 4 MiB
//     // stdout/stderr. Whether its time counts against the hook's
//     // own-time cap (10s pre-2.1.339, 40s after) is UNVERIFIED.
//     // const result = await $.process.run({ ... });
//     // Parse keep/tombstone decisions; build the answer:
//     //   kept:     original message objects, unchanged (handle kept)
//     //   dropped:  omitted; receipt recorded in the tombstone store
//     //   receipts: one synthetic message, shape UNVERIFIED, e.g.
//     //             { role: 'user', text: indexPointer, toolUses: [] }
//     // Return null on any doubt so the caller falls back to next(e).
//   }
async function compactViaShell($, e) {
  void $;
  void e;
  return null;
}
