import assert from "node:assert/strict";
import { chmodSync, mkdirSync, mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import test from "node:test";

import keepReceiptsPi from "../pi/index.mjs";
import { projectId } from "../shared/runtime.mjs";

function runtimeThatWritesSummary(tmp) {
  const file = path.join(tmp, "keep-receipts");
  writeFileSync(file, `#!/usr/bin/env node
let input = ""; process.stdin.on("data", c => input += c);
process.stdin.on("end", () => {
  const auth = process.env.OPENROUTER_API_KEY ? "yes" : "no";
  const project = process.argv[process.argv.indexOf("--project") + 1];
  console.log(JSON.stringify({ summary: "compact auth=" + auth + " project=" + project, receipts: 2, backend: "heuristic" }));
});
`);
  chmodSync(file, 0o755);
  return file;
}

test("Pi extension registers MCP and returns replacement compaction", async () => {
  const tmp = mkdtempSync(path.join(tmpdir(), "kr-pi-"));
  const runtime = runtimeThatWritesSummary(tmp);
  const old = process.env.KEEP_RECEIPTS_BIN;
  process.env.KEEP_RECEIPTS_BIN = runtime;
  try {
    const servers = [];
    const handlers = new Map();
    const pi = {
      registerMcpServer: (name, config) => servers.push([name, config]),
      on: (name, handler) => handlers.set(name, handler),
    };
    keepReceiptsPi(pi);
    assert.equal(servers[0][0], "keep-receipts");
    assert.equal(servers[0][1].command, runtime);
    assert.ok(servers[0][1].args.includes("--project"));
    assert.equal(servers[0][1].exposure, "direct");
    const registeredProject = servers[0][1].args[servers[0][1].args.indexOf("--project") + 1];
    assert.equal(registeredProject, projectId(process.cwd()));
    const sessionCwd = path.join(tmp, "other-project");
    mkdirSync(sessionCwd);
    const result = await handlers.get("session_before_compact")({
      preparation: {
        firstKeptEntryId: "entry-7",
        tokensBefore: 1234,
        messagesToSummarize: [{ role: "user", content: "old" }],
        turnPrefixMessages: [],
      },
    }, {
      cwd: sessionCwd,
      modelRegistry: { getApiKeyForProvider: async () => "sk-test-not-logged" },
    });
    assert.equal(result.compaction.summary, `compact auth=yes project=${registeredProject}`);
    assert.equal(result.compaction.firstKeptEntryId, "entry-7");
    assert.equal(result.compaction.tokensBefore, 1234);
    assert.equal(result.compaction.details.receipts, 2);
  } finally {
    if (old === undefined) delete process.env.KEEP_RECEIPTS_BIN;
    else process.env.KEEP_RECEIPTS_BIN = old;
  }
});

test("Pi extension fails open with missing runtime", async () => {
  const old = process.env.KEEP_RECEIPTS_BIN;
  const oldPath = process.env.PATH;
  process.env.KEEP_RECEIPTS_BIN = path.join(tmpdir(), "does-not-exist");
  process.env.PATH = "";
  try {
    const handlers = new Map();
    keepReceiptsPi({ registerMcpServer: () => {}, on: (n, h) => handlers.set(n, h) });
    const result = await handlers.get("session_before_compact")({
      preparation: { firstKeptEntryId: "e1", tokensBefore: 10, messagesToSummarize: [{ role: "user", content: "x" }] },
    }, {});
    assert.equal(result, undefined);
  } finally {
    process.env.PATH = oldPath;
    if (old === undefined) delete process.env.KEEP_RECEIPTS_BIN;
    else process.env.KEEP_RECEIPTS_BIN = old;
  }
});
