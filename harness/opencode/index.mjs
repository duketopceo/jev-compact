import { compact, findRuntime, projectId } from "../shared/runtime.mjs";

async function hookMessages(ctx, event) {
  for (const candidate of [event?.messages, event?.context, event?.messagesToSummarize]) {
    if (Array.isArray(candidate) && candidate.length) return candidate;
  }
  if (ctx?.session?.context && event?.sessionID) {
    try {
      const messages = await ctx.session.context({ sessionID: event.sessionID });
      if (Array.isArray(messages)) return messages;
    } catch {
      return [];
    }
  }
  return [];
}

const definition = {
  id: "keep-receipts",
  async setup(ctx) {
    const cwd = ctx?.location?.directory || process.cwd();
    const project = projectId(cwd);
    const runtime = findRuntime();
    if (runtime && typeof ctx?.mcp?.transform === "function") {
      try {
        await ctx.mcp.transform((editor) => {
          editor.set("keep-receipts", {
            type: "local",
            command: [runtime, "mcp", "serve", "--project", project],
          });
        });
      } catch {
        // MCP registration must never stop the session from loading.
      }
    }
    if (typeof ctx?.session?.hook !== "function") return;
    await ctx.session.hook("compaction", async (event) => {
      try {
        if (!runtime) return;
        const messages = await hookMessages(ctx, event);
        const out = await compact({
          runtime,
          messages,
          harness: "opencode",
          project,
          cwd,
        });
        if (out.ok) event.result = { summary: out.result.summary };
      } catch {
        return;
      }
    });
  },
};

let exported = definition;
try {
  const mod = await import("@opencode/plugin");
  if (typeof mod.Plugin?.define === "function") exported = mod.Plugin.define(definition);
} catch {
  // The plain definition is the same shape and keeps local tests dependency-free.
}
export default exported;
