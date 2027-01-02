#!/usr/bin/env node
// Check the OpenWiki guides against the current source, or refresh them. Calls no model.
//
// Usage: devtools/wiki install                 download the pinned openwiki into ~/.cache, once for each computer
//        devtools/wiki check [--base COMMIT]   stale claims, missing coverage and wrong first answers
//        devtools/wiki begin                   start or resume a refresh and list the claims to fix
//        devtools/wiki submit_plan|next_page|inspect_page_claims|submit_page|finish [JSON | -]
//        devtools/wiki split                   convert an existing wiki: one checkpoint file for each guide in .pages
//        devtools/wiki join                    write the combined .page-manifest.json of plain OpenWiki from them
//        devtools/wiki search|read JSON        the same retrieval as the openwiki_search and openwiki_read tools
//
// JSON holds the tool's arguments without root and runId, and - reads it from standard input. The steps are in
// docs/openwiki.md. Needs Node 22.22 or later. Without them it exits with 77.
import { execFileSync, spawn, spawnSync } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, renameSync, rmSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import { basename, dirname, join } from "node:path";
import { createInterface } from "node:readline";
import { fileURLToPath } from "node:url";
import { joinCheckpoints, splitCheckpoints } from "./checkpoints.mjs";

const VERSION = "0.11.0";
const RUN = ["submit_plan", "next_page", "inspect_page_claims", "submit_page", "finish"];
const here = dirname(fileURLToPath(import.meta.url));
const [command, ...rest] = process.argv.slice(2);
if (!command || command === "help" || [command, rest[0]].some((word) => ["-h", "--help"].includes(word))) {
  const lines = readFileSync(fileURLToPath(import.meta.url), "utf8").split("\n").slice(1);
  console.log(lines.slice(0, lines.findIndex((l) => !l.startsWith("//"))).map((l) => l.slice(3)).join("\n"));
  process.exit(command ? 0 : 2);
}
if (!["install", "check", "begin", "split", "join", "search", "read", ...RUN].includes(command)) {
  console.error(`Unknown command ${command}. See devtools/wiki --help.`);
  process.exit(2);
}
const [major, minor] = process.versions.node.split(".").map(Number);
if (major < 22 || (major === 22 && minor < 22)) {
  console.error(`openwiki needs Node.js 22.22 or later, and this is ${process.versions.node}.`);
  process.exit(77);
}
const root = execFileSync("git", ["rev-parse", "--show-toplevel"], { encoding: "utf8" }).trim();
// The checker and its policy sit beside this file. A project can also keep just the policy in devtools/lib.
const policy = [join(root, "devtools/lib"), here].map((folder) => join(folder, "knowledge.json")).find(existsSync);
const wikiFolder = policy ? JSON.parse(readFileSync(policy, "utf8")).directory : "openwiki";
if (command === "split" || command === "join") {
  joinCheckpoints(root, wikiFolder);
  if (command === "split") splitCheckpoints(root, wikiFolder);
  process.exit(0);
}
const cache = join(process.env.XDG_CACHE_HOME || join(homedir(), ".cache"), "openwiki-cli");
const cli = join(cache, VERSION, "node_modules/openwiki");
if (!existsSync(cli)) {
  if (command !== "install") {
    console.error(`openwiki ${VERSION} is not installed. Run devtools/wiki install once with a network connection.`);
    process.exit(77);
  }
  mkdirSync(cache, { recursive: true });
  const fresh = mkdtempSync(join(cache, "new-"));
  const args = ["install", "--prefix", fresh, "--no-audit", "--no-fund", "--ignore-scripts", "--loglevel=error"];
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
if (command === "install") {
  console.log(`openwiki ${VERSION} is installed.`);
  process.exit(0);
}
if (command === "check") {
  const args = [join(here, "knowledge.mjs"), "--cli", cli, ...(policy ? ["--policy", policy] : []), ...rest];
  process.exit(spawnSync(process.execPath, args, { cwd: root, stdio: "inherit" }).status ?? 1);
}

const input = rest[0] === "-" ? readFileSync(0, "utf8") : (rest[0] ?? "{}");
const args = JSON.parse(input);
const refreshing = command !== "search" && command !== "read"; // these two do not need the manifest
// This also takes over what a step wrote that was killed before it could split the manifest again.
if (refreshing) joinCheckpoints(root, wikiFolder);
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
  if (error || result.isError) throw Error(error?.message ?? result.content.map((part) => part.text).join("\n"));
  return result.structuredContent ?? result;
}
// OpenWiki adds its own block to the agent instructions. Drop it unless the project has staged or committed one. Comparing
// with Git's index also cleans up after an interrupted run, and leaves other edits alone.
function dropBlock(name) {
  if (!existsSync(join(root, name))) return;
  const file = realpathSync(join(root, name)); // one of the two is often a link to the other
  const show = ["-C", dirname(file), "show", `:./${basename(file)}`];
  const tracked = spawnSync("git", show, { encoding: "utf8" }).stdout ?? "";
  if (tracked.includes("<!-- OPENWIKI:START -->")) return;
  const text = readFileSync(file, "utf8");
  const clean = text.replace(/\n*<!-- OPENWIKI:START -->[\s\S]*?<!-- OPENWIKI:END -->\n?/, "\n");
  if (clean !== text) writeFileSync(file, clean);
}
// OpenWiki needs this file and its status. Its time and commit change on every refresh, so two branches that refresh
// different pages would conflict. Git has both, and the checkpoint of each page has the commit of its last check.
function fixRecord(directory) {
  const file = join(root, directory, ".last-update.json");
  const { status, language } = JSON.parse(readFileSync(file, "utf8"));
  if (status !== "complete") return;
  const record = { updatedAt: "1970-01-01T00:00:00.000Z", command: "update", model: "see-git-log", status, language };
  writeFileSync(file, JSON.stringify(record, null, 2) + "\n");
}
const client = { name: "devtools-wiki", version: "1" };
try {
  await ask("initialize", { protocolVersion: "2024-11-05", capabilities: {}, clientInfo: client });
  send({ method: "notifications/initialized" });
  let answer;
  if (!refreshing) answer = await call(command, { root, ...args });
  else {
    answer = await call("begin", { root, mode: "update" }); // resumes a saved run
    const directory = answer.wikiDirectory;
    if (command !== "begin") {
      if (!answer.runId) throw Error(`Nothing was sent: the wiki has no refresh to continue (${answer.status}).`);
      answer = await call(command, { ...args, runId: answer.runId });
    }
    fixRecord(directory);
  }
  console.log(JSON.stringify(answer, null, 1));
} catch (error) {
  console.error(error.message);
  process.exitCode = 1;
} finally {
  server.stdin.end();
  if (refreshing) {
    ["AGENTS.md", "CLAUDE.md"].forEach(dropBlock);
    splitCheckpoints(root, wikiFolder);
  }
}
