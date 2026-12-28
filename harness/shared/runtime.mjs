import { spawn } from "node:child_process";
import { createHash } from "node:crypto";
import { accessSync, constants, statSync } from "node:fs";
import { homedir } from "node:os";
import path from "node:path";

const MAX_STDOUT_BYTES = 2 * 1024 * 1024;
const MAX_MESSAGE_CHARS = 200_000;

function isExecutable(file) {
  try {
    accessSync(file, constants.X_OK);
    return statSync(file).isFile();
  } catch {
    return false;
  }
}

export function findRuntime(env = process.env, home = homedir()) {
  const candidates = [];
  if (env.KEEP_RECEIPTS_BIN) candidates.push(env.KEEP_RECEIPTS_BIN);
  for (const dir of String(env.PATH || "").split(path.delimiter)) {
    if (dir) candidates.push(path.join(dir, "keep-receipts"));
  }
  candidates.push(path.join(home, ".local", "bin", "keep-receipts"));
  return candidates.find(isExecutable) || null;
}

export function projectId(cwd = process.cwd()) {
  const resolved = path.resolve(cwd);
  const name = path.basename(resolved).toLowerCase().replace(/[^a-z0-9_-]+/g, "-") || "project";
  const hash = createHash("sha256").update(resolved).digest("hex").slice(0, 12);
  return `${name.slice(0, 32)}-${hash}`;
}

function stringifyValue(value) {
  if (typeof value === "string") return value;
  if (value === undefined) return "";
  if (value === null) return "null";
  try {
    const text = JSON.stringify(value);
    return text === undefined ? String(value) : text;
  } catch {
    return String(value);
  }
}

function resultText(value) {
  if (typeof value === "string") return value;
  if (Array.isArray(value)) return value.map(resultText).filter(Boolean).join("\n");
  if (value && typeof value === "object") {
    if (typeof value.text === "string") return value.text;
    if (["json", "text", "error", "content"].includes(value.type) && "value" in value) {
      return resultText(value.value);
    }
  }
  return stringifyValue(value);
}

function textFromContent(content) {
  if (typeof content === "string") return content;
  if (!Array.isArray(content)) return "";
  const parts = [];
  for (const block of content) {
    if (typeof block === "string") {
      parts.push(block);
    } else if (block && typeof block === "object") {
      if (["toolCall", "tool_call", "tool-call"].includes(block.type)) {
        const name = block.name ?? block.toolName ?? "call";
        const args = block.arguments ?? block.input ?? block.args ?? {};
        parts.push(`tool ${name}: ${stringifyValue(args)}`);
      } else if (["toolResult", "tool_result", "tool-result"].includes(block.type)) {
        const name = block.name ?? block.toolName ?? "call";
        const result = block.result ?? block.output ?? block.content ?? "";
        parts.push(`tool result ${name}: ${resultText(result)}`);
      } else if (typeof block.text === "string") {
        parts.push(block.text);
      }
    }
  }
  return parts.join("\n");
}

export function serializeMessages(messages) {
  const rows = [];
  for (const message of Array.isArray(messages) ? messages : []) {
    if (!message || typeof message !== "object") continue;
    const source = message.message && typeof message.message === "object"
      ? message.message
      : message.info && typeof message.info === "object"
        ? message.info
        : message;
    const role = String(source.role || message.role || "other");
    const text = textFromContent(
      source.content ?? message.content ?? source.parts ?? message.parts
        ?? source.text ?? message.text,
    );
    if (!text.trim()) continue;
    rows.push({ role, content: text.slice(0, MAX_MESSAGE_CHARS) });
  }
  return rows;
}

export function compact({ runtime, messages, harness, cwd = process.cwd(), env = {}, timeoutMs = 30_000, project }) {
  if (!runtime) return Promise.resolve({ ok: false, error: "runtime_or_messages_missing" });
  const rows = serializeMessages(messages);
  if (rows.length === 0) return Promise.resolve({ ok: false, error: "runtime_or_messages_missing" });
  const targetProject = project || projectId(cwd);
  return new Promise((resolve) => {
    const args = ["compact", "--stdin", "--hook", "--harness", harness, "--project", targetProject];
    const child = spawn(runtime, args, {
      cwd,
      env: { ...process.env, ...env },
      stdio: ["pipe", "pipe", "ignore"],
    });
    let stdout = "";
    let settled = false;
    let totalBytes = 0;
    const finish = (value) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      resolve(value);
    };
    const timer = setTimeout(() => {
      child.kill("SIGTERM");
      finish({ ok: false, error: "timeout" });
    }, timeoutMs);
    child.stdout.setEncoding("utf8");
    child.stdout.on("data", (chunk) => {
      if (settled) return;
      totalBytes += Buffer.byteLength(chunk);
      if (totalBytes > MAX_STDOUT_BYTES) {
        child.kill("SIGTERM");
        finish({ ok: false, error: "output_too_large" });
        return;
      }
      stdout += chunk;
    });
    child.stdin.on("error", () => {
      child.kill("SIGTERM");
      finish({ ok: false, error: "stdin_failed" });
    });
    child.on("error", () => finish({ ok: false, error: "spawn_failed" }));
    child.on("close", (code) => {
      if (code !== 0) {
        finish({ ok: false, error: "cli_failed" });
        return;
      }
      try {
        const result = JSON.parse(stdout.trim().split("\n").at(-1) || "");
        if (!result || typeof result.summary !== "string" || !result.summary.trim()) {
          finish({ ok: false, error: "invalid_result" });
          return;
        }
        finish({ ok: true, result });
      } catch {
        finish({ ok: false, error: "invalid_json" });
      }
    });
    child.stdin.end(rows.map((row) => JSON.stringify(row)).join("\n") + "\n");
  });
}
