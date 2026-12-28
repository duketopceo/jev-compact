import assert from "node:assert/strict";
import { chmodSync, mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import test from "node:test";

import plugin from "../opencode/index.mjs";
import { projectId } from "../shared/runtime.mjs";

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

test("OpenCode V2 hook sets result on success", async () => {
  const tmp = mkdtempSync(path.join(tmpdir(), "kr-oc-"));
  const runtime = path.join(tmp, "keep-receipts");
  const expectedProject = projectId(tmp);
  writeFileSync(runtime, `#!/usr/bin/env node
let input = ""; process.stdin.on("data", c => input += c);
process.stdin.on("end", () => {
  const argv = process.argv.slice(2);
  const harness = argv[argv.indexOf("--harness") + 1];
  const project = argv[argv.indexOf("--project") + 1];
  if (harness !== "opencode" || project !== ${JSON.stringify(expectedProject)} || !argv.includes("--hook")) process.exit(4);
  console.log(JSON.stringify({ summary: "oc-kept:" + harness + ":" + project }));
});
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
    assert.deepEqual(mcp[1].command.slice(1), ["mcp", "serve", "--project", expectedProject]);
    assert.equal(mcp[1].type, "local");
    assert.equal(hook[0], "compaction");
    const event = {
      sessionID: "s1",
      messages: [{ info: { role: "user" }, parts: [{ type: "text", text: "old" }] }],
    };
    await hook[1](event);
    assert.deepEqual(event.result, { summary: `oc-kept:opencode:${expectedProject}` });
  } finally {
    if (old === undefined) delete process.env.KEEP_RECEIPTS_BIN;
    else process.env.KEEP_RECEIPTS_BIN = old;
  }
});

test("OpenCode V2 hook leaves result untouched when runtime is missing", async () => {
  const home = mkdtempSync(path.join(tmpdir(), "kr-home-"));
  await withEnv({
    KEEP_RECEIPTS_BIN: path.join(tmpdir(), "missing-kr"),
    PATH: "",
    HOME: home,
    USERPROFILE: home,
  }, async () => {
    let hook;
    const ctx = {
      location: { directory: tmpdir() },
      session: { hook: async (name, fn) => { hook = [name, fn]; } },
    };
    await plugin.setup(ctx);
    const event = { messages: [{ role: "user", content: "old" }] };
    await hook[1](event);
    assert.equal(event.result, undefined);
  });
});
