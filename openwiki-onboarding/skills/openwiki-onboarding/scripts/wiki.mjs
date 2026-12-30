#!/usr/bin/env node
// Check the OpenWiki guides against the current source, or refresh them. Calls no model.
//
// Usage: devtools/wiki check [--base COMMIT]   stale claims, missing coverage and wrong first answers
//        devtools/wiki begin                   start or resume a refresh and list the claims to fix
//        devtools/wiki submit_plan|next_page|inspect_page_claims|submit_page|finish [JSON | -]
//        devtools/wiki search|read JSON        the same retrieval as the openwiki_search and openwiki_read tools
//
// JSON holds the tool's arguments without root and runId, and - reads it from standard input. The steps are in
// docs/openwiki.md. Needs Node 22.22 or later. The first run downloads the pinned openwiki into ~/.cache.
import { execFileSync, spawn, spawnSync } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, renameSync, rmSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import { dirname, join } from "node:path";
import { createInterface } from "node:readline";
import { fileURLToPath } from "node:url";

const VERSION = "0.11.0";
const RUN = ["submit_plan", "next_page", "inspect_page_claims", "submit_page", "finish"];
const here = dirname(fileURLToPath(import.meta.url));
const [command, ...rest] = process.argv.slice(2);
if (!command || ["-h", "--help", "help"].includes(command)) {
  const lines = readFileSync(fileURLToPath(import.meta.url), "utf8").split("\n").slice(1);
  console.log(lines.slice(0, lines.findIndex((l) => !l.startsWith("//"))).map((l) => l.slice(3)).join("\n"));
  process.exit(command ? 0 : 2);
}
if (!["check", "begin", "search", "read", ...RUN].includes(command)) {
  console.error(`Unknown command ${command}. See devtools/wiki --help.`);
  process.exit(2);
}
const root = execFileSync("git", ["rev-parse", "--show-toplevel"], { encoding: "utf8" }).trim();
const cache = join(process.env.XDG_CACHE_HOME || join(homedir(), ".cache"), "openwiki-cli");
const cli = join(cache, VERSION, "node_modules/openwiki");
if (!existsSync(cli)) {
  mkdirSync(cache, { recursive: true });
  const fresh = mkdtempSync(join(cache, "new-"));
  const args = ["install", "--prefix", fresh, "--no-audit", "--no-fund", "--ignore-scripts", "--silent"];
  const { status } = spawnSync("npm", [...args, `openwiki@${VERSION}`], { stdio: ["ignore", 2, 2] });
  if (status !== 0) {
    rmSync(fresh, { recursive: true, force: true });
    throw Error(`Could not install openwiki@${VERSION}`);
  }
  try {
    renameSync(fresh, join(cache, VERSION));
  } catch (error) {
    rmSync(fresh, { recursive: true, force: true });
    if (!existsSync(cli)) throw error; // otherwise another run installed it first
  }
}
if (command === "check") {
  const checker = [join(here, "lib/knowledge.mjs"), join(here, "knowledge.mjs")].find((file) => existsSync(file));
  const policy = join(root, "devtools/lib/knowledge.json");
  const args = [checker, "--cli", cli, ...(existsSync(policy) ? ["--policy", policy] : []), ...rest];
  process.exit(spawnSync(process.execPath, args, { cwd: root, stdio: "inherit" }).status ?? 1);
}

const input = rest[0] === "-" ? readFileSync(0, "utf8") : (rest[0] ?? "{}");
const args = JSON.parse(input);
const server = spawn(process.execPath, [join(cli, "dist/cli/cli.js"), "mcp", "--host", "claude"], {
  cwd: root,
  env: { ...process.env, OPENWIKI_TELEMETRY_DISABLED: "1" },
  stdio: ["pipe", "pipe", "inherit"],
});
const waiting = new Map();
createInterface({ input: server.stdout }).on("line", (line) => {
  const message = JSON.parse(line);
  waiting.get(message.id)?.(message);
});
server.on("exit", () => waiting.forEach((settle) => settle({ error: { message: "OpenWiki ended early" } })));
const send = (message) => server.stdin.write(JSON.stringify({ jsonrpc: "2.0", ...message }) + "\n");
let id = 0;
const ask = (method, params) =>
  new Promise((settle) => {
    waiting.set(++id, settle);
    send({ id, method, params });
  });
async function call(tool, toolArgs) {
  const { result, error } = await ask("tools/call", { name: `openwiki_${tool}`, arguments: toolArgs });
  if (error || result.isError) {
    console.error(error?.message ?? result.content.map((part) => part.text).join("\n"));
    process.exit(1);
  }
  return result.structuredContent ?? result;
}
const client = { name: "devtools-wiki", version: "1" };
await ask("initialize", { protocolVersion: "2024-11-05", capabilities: {}, clientInfo: client });
send({ method: "notifications/initialized" });
let answer;
if (command === "search" || command === "read") answer = await call(command, { root, ...args });
else {
  // Each call resumes the saved run. OpenWiki also adds its own block to the agent instructions, which stay ours.
  const guides = ["AGENTS.md", "CLAUDE.md"].map((name) => join(root, name)).filter((file) => existsSync(file));
  const before = guides.map((file) => readFileSync(file, "utf8"));
  answer = await call("begin", { root, mode: "update" });
  if (command !== "begin" && answer.runId) answer = await call(command, { ...args, runId: answer.runId });
  guides.forEach((file, i) => readFileSync(file, "utf8") !== before[i] && writeFileSync(file, before[i]));
}
console.log(JSON.stringify(answer, null, 1));
server.stdin.end();
