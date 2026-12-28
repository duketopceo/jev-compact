import assert from "node:assert/strict";
import { chmodSync, mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import test from "node:test";

import { compact, findRuntime, projectId, serializeMessages } from "../shared/runtime.mjs";

function runtimeScript(body) {
  const dir = mkdtempSync(path.join(tmpdir(), "kr-runtime-"));
  const file = path.join(dir, "keep-receipts");
  writeFileSync(file, `#!/usr/bin/env node\n${body}\n`);
  chmodSync(file, 0o755);
  return file;
}

test("runtime discovery honors explicit binary then PATH", () => {
  const explicit = runtimeScript("process.exit(0)");
  assert.equal(findRuntime({ KEEP_RECEIPTS_BIN: explicit, PATH: "" }, tmpdir()), explicit);
  const dir = path.dirname(explicit);
  assert.equal(findRuntime({ PATH: dir }, tmpdir()), explicit);
  assert.equal(findRuntime({ PATH: "" }, path.join(tmpdir(), "missing")), null);
});

test("project ids are stable and path scoped", () => {
  const a = projectId("/tmp/My Project");
  assert.equal(a, projectId("/tmp/My Project"));
  assert.notEqual(a, projectId("/tmp/Other Project"));
  assert.match(a, /^my-project-[a-f0-9]{12}$/);
});

test("messages serialize text and tool calls", () => {
  const rows = serializeMessages([
    { role: "user", content: [{ type: "text", text: "hello" }] },
    { role: "assistant", content: [{ type: "toolCall", name: "read", arguments: { path: "x" } }] },
    {
      role: "assistant",
      content: [
        { type: "tool-call", toolName: "bash", input: { command: "pwd" } },
        { type: "tool-result", toolName: "bash", result: { type: "content", value: [{ type: "text", text: "/tmp" }] } },
      ],
    },
    { info: { role: "user" }, parts: [{ type: "text", text: "parts form" }] },
    { role: "system", content: "   " },
  ]);
  assert.equal(rows.length, 4);
  assert.equal(rows[0].content, "hello");
  assert.match(rows[1].content, /tool read:/);
  assert.equal(rows[2].content, 'tool bash: {"command":"pwd"}\ntool result bash: /tmp');
  assert.equal(rows[3].content, "parts form");
});

test("compact sends stdin and parses hook output", async () => {
  const runtime = runtimeScript(`
    let input = ""; process.stdin.on("data", c => input += c);
    process.stdin.on("end", () => {
      const rows = input.trim().split("\\n").map(JSON.parse);
      const project = process.argv[process.argv.indexOf("--project") + 1];
      if (!process.argv.includes("--hook") || rows.length !== 1) process.exit(3);
      console.log(JSON.stringify({ summary: project, receipts: 1, backend: "heuristic" }));
    });
  `);
  const out = await compact({
    runtime,
    messages: [{ role: "user", content: "hello" }],
    harness: "pi",
    cwd: tmpdir(),
  });
  assert.equal(out.ok, true);
  assert.equal(out.result.summary, projectId(tmpdir()));
});

test("compact fails open on missing runtime, timeout, and malformed output", async () => {
  assert.equal((await compact({ runtime: null, messages: [{ role: "user", content: "x" }], harness: "pi", project: "p" })).ok, false);
  const slow = runtimeScript("setTimeout(() => {}, 5000)");
  const timed = await compact({ runtime: slow, messages: [{ role: "user", content: "x" }], harness: "pi", project: "p", timeoutMs: 30 });
  assert.deepEqual(timed, { ok: false, error: "timeout" });
  const bad = runtimeScript("console.log('not json')");
  const parsed = await compact({ runtime: bad, messages: [{ role: "user", content: "x" }], harness: "pi", project: "p" });
  assert.deepEqual(parsed, { ok: false, error: "invalid_json" });
});

test("compact fails open when child closes stdin early", async () => {
  const runtime = runtimeScript("process.exit(0)");
  const messages = Array.from({ length: 20 }, (_, index) => ({
    role: "user",
    content: "x".repeat(200_000) + index,
  }));
  const out = await compact({
    runtime,
    messages,
    harness: "pi",
    project: "p",
    timeoutMs: 2000,
  });
  assert.equal(out.ok, false);
});
