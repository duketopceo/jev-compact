import assert from "node:assert/strict";
import { chmodSync, mkdirSync, mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import test from "node:test";

import keepReceiptsPi from "../pi/index.mjs";
import { projectId } from "../shared/runtime.mjs";

function runtimeThatWritesSummary(tmp, { includeInput = false } = {}) {
  const file = path.join(tmp, "keep-receipts");
  writeFileSync(file, `#!/usr/bin/env node
let input = ""; process.stdin.on("data", c => input += c);
process.stdin.on("end", () => {
  const auth = process.env.OPENROUTER_API_KEY ? "yes" : "no";
  const project = process.argv[process.argv.indexOf("--project") + 1];
  const rows = input.trim().split("\\n").filter(Boolean).map(JSON.parse);
  const summary = ${includeInput}
    ? rows.map(row => row.role + ":" + row.content).join("|")
    : "compact auth=" + auth + " project=" + project;
  console.log(JSON.stringify({ summary, receipts: 2, backend: "heuristic" }));
});
`);
  chmodSync(file, 0o755);
  return file;
}

function withEnv(overrides, run) {
  const saved = {};
  for (const key of Object.keys(overrides)) saved[key] = process.env[key];
  for (const [key, value] of Object.entries(overrides)) process.env[key] = value;
  return Promise.resolve()
    .then(run)
    .finally(() => {
      for (const [key, value] of Object.entries(saved)) {
        if (value === undefined) delete process.env[key];
        else process.env[key] = value;
      }
    });
}

test("Pi extension registers MCP and returns replacement compaction", async () => {
  const tmp = mkdtempSync(path.join(tmpdir(), "kr-pi-"));
  const runtime = runtimeThatWritesSummary(tmp);
  await withEnv({ KEEP_RECEIPTS_BIN: runtime }, async () => {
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
  });
});

test("Pi repeated compaction includes previousSummary", async () => {
  const tmp = mkdtempSync(path.join(tmpdir(), "kr-pi-"));
  const runtime = runtimeThatWritesSummary(tmp, { includeInput: true });
  await withEnv({ KEEP_RECEIPTS_BIN: runtime }, async () => {
    const handlers = new Map();
    keepReceiptsPi({
      registerMcpServer: () => {},
      on: (name, handler) => handlers.set(name, handler),
    });
    const result = await handlers.get("session_before_compact")({
      preparation: {
        firstKeptEntryId: "entry-8",
        tokensBefore: 4321,
        previousSummary: "EARLIER SUMMARY MARKER",
        messagesToSummarize: [{ role: "user", content: "new turn" }],
        turnPrefixMessages: [],
      },
    }, {});
    assert.match(result.compaction.summary, /assistant:EARLIER SUMMARY MARKER/);
    assert.match(result.compaction.summary, /user:new turn/);
  });
});

test("Pi leaves native compaction untouched without MCP registration", async () => {
  const tmp = mkdtempSync(path.join(tmpdir(), "kr-pi-"));
  const runtime = runtimeThatWritesSummary(tmp);
  await withEnv({ KEEP_RECEIPTS_BIN: runtime }, async () => {
    const handlers = new Map();
    keepReceiptsPi({ on: (name, handler) => handlers.set(name, handler) });
    const result = await handlers.get("session_before_compact")({
      preparation: {
        firstKeptEntryId: "entry-9",
        tokensBefore: 10,
        messagesToSummarize: [{ role: "user", content: "x" }],
      },
    }, {});
    assert.equal(result, undefined);
  });
});

test("Pi extension fails open with missing runtime", async () => {
  const home = mkdtempSync(path.join(tmpdir(), "kr-home-"));
  await withEnv({
    KEEP_RECEIPTS_BIN: path.join(tmpdir(), "does-not-exist"),
    PATH: "",
    HOME: home,
    USERPROFILE: home,
  }, async () => {
    const handlers = new Map();
    keepReceiptsPi({ registerMcpServer: () => {}, on: (n, h) => handlers.set(n, h) });
    const result = await handlers.get("session_before_compact")({
      preparation: { firstKeptEntryId: "e1", tokensBefore: 10, messagesToSummarize: [{ role: "user", content: "x" }] },
    }, {});
    assert.equal(result, undefined);
  });
});
