import { compact, findRuntime, projectId } from "../shared/runtime.mjs";

async function piApiKey(ctx) {
  try {
    const registry = ctx?.modelRegistry;
    if (!registry) return undefined;
    if (typeof registry.getApiKeyForProvider === "function") {
      const key = await registry.getApiKeyForProvider("openrouter");
      if (typeof key === "string" && key) return key;
    }
    if (typeof registry.getProviderAuth === "function") {
      const result = await registry.getProviderAuth("openrouter");
      const key = result?.auth?.apiKey ?? result?.apiKey;
      if (typeof key === "string" && key) return key;
    }
  } catch {
    return undefined;
  }
  return undefined;
}

export default function keepReceiptsPi(pi) {
  const loadCwd = process.cwd();
  const mcpProject = projectId(loadCwd);
  const runtime = findRuntime();
  const hasMcp = typeof pi.registerMcpServer === "function";
  if (runtime && hasMcp) {
    try {
      pi.registerMcpServer("keep-receipts", {
        command: runtime,
        args: ["mcp", "serve", "--project", mcpProject],
        exposure: "direct",
      });
    } catch {
      // MCP registration must never stop the session from loading.
    }
  }
  pi.on("session_before_compact", async (event, ctx) => {
    try {
      const prep = event?.preparation;
      if (!runtime || !hasMcp || !prep || !prep.firstKeptEntryId) return;
      const previousSummary = typeof prep.previousSummary === "string"
        ? prep.previousSummary
        : "";
      const messages = [
        ...(previousSummary.trim()
          ? [{ role: "assistant", content: previousSummary }]
          : []),
        ...(prep.messagesToSummarize || []),
        ...(prep.turnPrefixMessages || []),
      ];
      if (!messages.length) return;
      const cwd = typeof ctx?.cwd === "string" && ctx.cwd ? ctx.cwd : loadCwd;
      const env = {};
      const key = await piApiKey(ctx);
      if (key) env.OPENROUTER_API_KEY = key;
      const out = await compact({
        runtime,
        messages,
        harness: "pi",
        cwd,
        env,
        project: mcpProject,
      });
      if (!out.ok) return;
      return {
        compaction: {
          summary: out.result.summary,
          firstKeptEntryId: prep.firstKeptEntryId,
          tokensBefore: prep.tokensBefore,
          details: {
            source: "keep-receipts",
            backend: out.result.backend,
            receipts: out.result.receipts,
          },
        },
      };
    } catch {
      return;
    }
  });
}
