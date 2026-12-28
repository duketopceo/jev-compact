import assert from "node:assert/strict";
import { chmodSync, mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import test from "node:test";

import plugin from "../opencode/index.mjs";

test("OpenCode V2 hook sets result on success", async () => {
  const tmp = mkdtempSync(path.join(tmpdir(), "kr-oc-"));
  const runtime = path.join(tmp, "keep-receipts");
  writeFileSync(runtime, `#!/usr/bin/env node
let input = ""; process.stdin.on("data", c => input += c);
process.stdin.on("end", () => console.log(JSON.stringify({ summary: "oc-kept" })));
`);
  chmodSync(runtime, 0o755);
  const old = process.env.KEEP_RECEIPTS_BIN;
  process.env.KEEP_RECEIPTS_BIN = runtime;
  try {
    let hook;
    let mcp;
    const ctx = {
      location: { directory: tmp },
      mcp: {
        transform: async (fn) => {
          fn({ set: (name, config) => { mcp = [name, config]; } });
        },
      },
      session: { hook: async (name, fn) => { hook = [name, fn]; } },
    };
    await plugin.setup(ctx);
    assert.equal(mcp[0], "keep-receipts");
    assert.deepEqual(mcp[1].command.slice(1), ["mcp", "serve", "--project", mcp[1].command.at(-1)]);
    assert.equal(mcp[1].type, "local");
    assert.equal(hook[0], "compaction");
    const event = {
      sessionID: "s1",
      messages: [{ info: { role: "user" }, parts: [{ type: "text", text: "old" }] }],
    };
    await hook[1](event);
    assert.deepEqual(event.result, { summary: "oc-kept" });
  } finally {
    if (old === undefined) delete process.env.KEEP_RECEIPTS_BIN;
    else process.env.KEEP_RECEIPTS_BIN = old;
  }
});

test("OpenCode V2 hook leaves result untouched when runtime is missing", async () => {
  const old = process.env.KEEP_RECEIPTS_BIN;
  const oldPath = process.env.PATH;
  process.env.KEEP_RECEIPTS_BIN = path.join(tmpdir(), "missing-kr");
  process.env.PATH = "";
  try {
    let hook;
    const ctx = {
      location: { directory: tmpdir() },
      session: { hook: async (name, fn) => { hook = [name, fn]; } },
    };
    await plugin.setup(ctx);
    const event = { messages: [{ role: "user", content: "old" }] };
    await hook[1](event);
    assert.equal(event.result, undefined);
  } finally {
    process.env.PATH = oldPath;
    if (old === undefined) delete process.env.KEEP_RECEIPTS_BIN;
    else process.env.KEEP_RECEIPTS_BIN = old;
  }
});
