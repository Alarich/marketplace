// Model-free checks for an OpenWiki repository. Run at its Git root.
import { execFileSync } from "node:child_process";
import { appendFileSync, constants, existsSync, readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { parseArgs } from "node:util";
import { checkpointName, readCheckpoints } from "./checkpoints.mjs";

const { values } = parseArgs({
  options: {
    base: { type: "string" },
    observations: { type: "string" },
    record: { type: "boolean" },
    policy: { type: "string" },
    cli: { type: "string", default: ".private/openwiki-cli/node_modules/openwiki" },
  },
});
const root = process.cwd();
const read = (file) => readFileSync(file, "utf8");
const policy = JSON.parse(read(values.policy ?? new URL("knowledge.json", import.meta.url)));
const git = (...args) => execFileSync("git", args, { encoding: "utf8", maxBuffer: 32 * 1024 * 1024 });
if (git("rev-parse", "--show-prefix").trim()) throw Error("Run at the Git root");
const cli = pathToFileURL(resolve(values.cli) + "/");
if (JSON.parse(read(new URL("package.json", cli))).version !== "0.11.0") throw Error("Install openwiki@0.11.0");
// These are the pinned native preflight and MCP retrieval implementations. No generation or writes.
const load = (name) => import(new URL("dist/" + name + ".js", cli).href);
const { OpenWikiIgnore } = await load("agent/openwiki-ignore");
const { RepositoryWikiPaths } = await load("repository-wiki/paths");
const { ClaimsStore } = await load("claims/brains/code/store");
const { RepositoryEvidenceResolver } = await load("claims/evidence/repository/resolver");
const { runClaimsPreflight } = await load("claims/brains/code/preflight");
const { searchWiki, readWikiSections } = await load("retrieval/wiki");
const { resolveWikiSearchScope } = await load("linking/wiki-workspaces");
const scope = await resolveWikiSearchScope(root);
if (
  scope.status !== "ready" ||
  scope.workspace ||
  scope.wikis.length !== 1 ||
  scope.wikis[0].root !== root ||
  scope.wikis[0].wikiDirectory !== policy.directory
)
  throw Error("Run in an isolated checkout with just the configured repository wiki");
const openWikiIgnore = await OpenWikiIgnore.load(root);
const paths = new RepositoryWikiPaths(policy.directory);
const store = new ClaimsStore(root, paths);
const resolver = new RepositoryEvidenceResolver({ rootDir: root, openWikiIgnore });
const pages = await store.discoverPages();
const { persisted, issues, orphanPages } = await runClaimsPreflight(store, resolver);
let errors = 0;
function problem(message) {
  errors++;
  console.error("Repair:", message);
}
const lastUpdate = JSON.parse(read(paths.directory + "/.last-update.json"));
if (!pages.includes(paths.quickstartPage) || lastUpdate.status !== "complete") {
  problem("Complete the native wiki update including quickstart");
} else if (lastUpdate.gitHead || lastUpdate.layoutFingerprint) {
  problem(
    `Run wiki begin, submit_plan '{"pages":[]}' and finish. The commit in .last-update.json makes parallel refreshes conflict`,
  );
}
for (const page of orphanPages) problem("Reconcile orphaned Claims for " + page);
// Each release changes these lines, and then a claim goes stale although nothing that it says has changed.
const versions = (policy.versions ?? []).map(({ files, line }) => {
  if (!Array.isArray(files) || !files.length || !line) throw Error("Each rule under versions needs files and a line");
  const names = git("ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", ...files).split("\0");
  return { files: new Set(names), line: new RegExp(line, "u") };
});
function versionLines(resource) {
  const [file, range] = resource.slice(7).split("#");
  const rules = versions.filter(({ files }) => files.has(file));
  if (!rules.length || !existsSync(file)) return [];
  const lines = read(file).split(/\r?\n/u);
  const [first, last] = range?.match(/\d+/gu)?.map(Number) ?? [1, lines.length];
  const found = [];
  for (let number = first; number <= Math.min(last ?? first, lines.length); number++)
    if (rules.some(({ line }) => line.test(lines[number - 1]))) found.push(`${file}#L${number}`);
  return found;
}
const checkpoints = readCheckpoints(root, paths.directory);
if (existsSync(paths.directory + "/.page-manifest.json"))
  problem(`Run wiki split. Parallel refreshes conflict in ${paths.directory}/.page-manifest.json`);
for (const file of checkpoints.orphans) problem("Delete the checkpoint of a guide that does not exist: " + file);
function checkCheckpoint(page, record) {
  const file = checkpointName(paths.directory, page);
  const checkpoint = checkpoints.pages[page];
  if (checkpoint && checkpoint.pageVersion === record?.pageVersion) return;
  if (!existsSync(file)) problem(`Refresh ${page}, which has no checkpoint ${file}`);
  else problem(`Refresh ${page}. Its checkpoint ${file} names another version than its claims`);
}
const owners = new Map();
let count = 0;
for (const page of pages) {
  const record = persisted.get(page);
  if (!record?.claims.length || record.pageVersion !== (await store.hashPage(page)))
    problem("Reconcile page and Claims " + page);
  checkCheckpoint(page, record);
  for (const claim of record?.claims ?? []) {
    count++;
    for (const { resource } of claim.evidence) {
      const file = resource.slice(7).split("#")[0];
      for (const line of versionLines(resource))
        problem(`Cite other lines than the version in ${line}: ${page} ${claim.id}`);
      if (!owners.has(file)) owners.set(file, new Set());
      owners.get(file).add(page);
    }
  }
}
for (const issue of issues) problem([issue.kind, issue.page, issue.claimId, ...issue.resources].join(" "));
const files = (...args) =>
  git(...args)
    .split("\0")
    .filter((file) => file && !openWikiIgnore.ignores(file));
if (!policy.coverage?.length || !policy.cases?.length) throw Error("Require source coverage and retrieval cases");
const deleted = new Set(files("ls-files", "-z", "--deleted"));
const required = files("ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", ...policy.coverage).filter(
  (file) => !deleted.has(file),
);
if (!required.length) problem("Coverage selection is empty");
for (const entry of policy.coverage) {
  const found = files("ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", entry);
  if (!found.some((file) => !deleted.has(file))) problem("Update the coverage entry that matches no file: " + entry);
}
for (const file of required) if (!owners.has(file)) problem("Register a material claim from " + file);
let passed = 0;
for (const { query, ref, includes, source } of policy.cases) {
  if (!query?.trim() || !ref?.includes("#") || !includes?.length || includes.some((s) => !s.trim()))
    throw Error("Invalid retrieval case");
  const { results } = await searchWiki(root, { query, limit: 3 });
  const top = results?.[0];
  if (top?.ref[0] !== ref) {
    problem(`Route "${query}" to ${ref}. First result was ${top?.ref[0] ?? "absent"}`);
    continue;
  }
  const [page, section] = ref.split("#");
  const answer = await readWikiSections(root, { page, sections: [section], wiki: top.wiki, includeProvenance: true });
  if (
    !owners.get(source)?.has("/" + page) ||
    !answer.provenance.sources.some((s) => s.resource === "repo://" + source)
  ) {
    problem("Recheck provenance for " + ref + " against " + source);
    continue;
  }
  const body = answer.sections[0].content.replace(/\s+/gu, " ");
  const missing = includes.filter((term) => !body.includes(term.trim().replace(/\s+/gu, " ")));
  if (missing.length) problem(`Restore or recheck ${ref} for "${query}": ${missing.join(", ")}`);
  else passed++;
}
console.log(
  `${pages.length} pages, ${count} claims, ${issues.length} evidence issues, ${required.length} required sources, ${passed}/${policy.cases.length} first results and reads passed`,
);

// Suggestions are review material. A changed file alone cannot prove a claim false.
if (values.base) {
  const tip = git("rev-parse", "--verify", "--end-of-options", values.base + "^{commit}").trim();
  // From where this branch left the base, or else every later change of the base would count as one of ours.
  const base = git("merge-base", tip, "HEAD").trim();
  const changed = new Set([
    ...files("diff", "--name-only", "--no-renames", "-z", base, "--"),
    ...files("ls-files", "-z", "--others", "--exclude-standard", "--", "*.md"),
  ]);
  const lesson = (file) =>
    policy.lessons && file.startsWith(policy.lessons + "/") && file.endsWith(".md") && !file.endsWith("/README.md");
  const ids = (text) => Array.from(text.matchAll(/^## ([a-z0-9-]+)\s*$/gm), (match) => match[1]);
  for (const file of changed) {
    if (owners.has(file)) console.log("Check", file, "against", ...[...owners.get(file)].sort());
    else if (!file.startsWith(paths.directory + "/") && file.endsWith(".md") && existsSync(file))
      console.log("Review uncited document", file, "for new questions or changes to the full-text selection.");
  }
  const lessons = [...changed].filter(lesson);
  if (lessons.length) {
    // A move consumes one removed heading. An identical heading that stayed in another file does not.
    const priorFiles = new Set(files("ls-tree", "-r", "-z", "--name-only", base, "--", ":(literal)" + policy.lessons));
    const removed = new Map();
    const added = [];
    for (const file of lessons) {
      const before = new Set(priorFiles.has(file) ? ids(git("cat-file", "blob", base + ":" + file)) : []);
      const current = await resolver.resolve("repo://" + file);
      for (const id of new Set(ids(current?.content ?? ""))) {
        if (!before.delete(id)) added.push({ file, id });
      }
      for (const id of before) removed.set(id, (removed.get(id) ?? 0) + 1);
    }
    // Use OpenWiki's Markdown parser so titles and angle brackets stay outside the destination.
    const requireCli = createRequire(new URL("package.json", cli));
    const { marked } = await import(pathToFileURL(requireCli.resolve("marked")).href);
    const linked = new Set();
    const origin = git("remote").split("\n").includes("origin") ? git("remote", "get-url", "origin").trim() : "";
    const github = origin.match(
      /^(?:(?:https?|ssh|git):\/\/)?(?:[^/]+@)?(?:ssh\.)?github\.com(?::\d+\/|[:/])([^/]+\/[^/]+?)\/?$/i,
    );
    const repository = github?.[1].replace(/\.git$/i, "").toLowerCase();
    for (const page of pages) {
      marked.walkTokens(marked.lexer(await store.readMarkdown(page)), (token) => {
        if (token.type !== "link" || !token.href.includes("#")) return;
        const url = URL.parse(token.href, "https://local.invalid" + page);
        if (!url) return;
        let path = url.pathname.slice(1);
        if (url.hostname === "github.com") {
          const blob = path.match(/^([^/]+\/[^/]+)\/blob\/[^/]+\/(.+)$/);
          if (!blob || blob[1].toLowerCase() !== repository) return;
          path = blob[2];
        } else if (url.origin !== "https://local.invalid") return;
        try {
          linked.add(decodeURIComponent(path + url.hash));
        } catch {
          // A malformed escape in one link must not prevent checking other lessons.
        }
      });
    }
    for (const { file, id } of added) {
      if (removed.get(id)) {
        removed.set(id, removed.get(id) - 1);
        continue;
      }
      const link = file + "#" + id;
      if (!linked.has(link))
        console.log("Propose: turn", link, "into a troubleshooting question with a source link and regression case.");
    }
  }
}

// Accept only deliberately prepared observations, never a transcript or telemetry export.
if (values.record && !values.observations) throw Error("Supply a private --observations file to record a discovery");
if (values.observations) {
  const groups = new Map();
  const recorded = new Map();
  const history = values.observations;
  const text = values.record && !existsSync(history) ? "" : read(history);
  async function accept(line) {
    const { event, page, question, answer, evidence } = JSON.parse(line);
    if (
      typeof page !== "string" ||
      !page.startsWith("/") ||
      !page.endsWith(".md") ||
      ![event, question, answer].every(
        (s) => typeof s === "string" && s.trim() && s.length <= 500 && !/[\r\n]/u.test(s),
      ) ||
      typeof evidence !== "string" ||
      !/^repo:\/\/.+#L\d+-L\d+$/u.test(evidence)
    )
      throw Error("Invalid observation or evidence");
    const key = JSON.stringify([page, question.trim().toLowerCase().replace(/\s+/gu, " ")]);
    if (!groups.has(key)) groups.set(key, new Map());
    const events = groups.get(key);
    const entry = { event, page, question, answer, evidence };
    // Reserve the identity even when the evidence is temporarily unavailable on this branch.
    const prior = recorded.get(event);
    if (prior && prior !== JSON.stringify(entry))
      throw Error("Conflicting observation ID. Correct or archive the previous row first.");
    recorded.set(event, JSON.stringify(entry));
    if (!pages.includes(page) || !(await resolver.resolve(evidence))) throw Error("Invalid observation or evidence");
    if (events.has(event)) return null;
    events.set(event, entry);
    return entry;
  }
  // In older logs the same event could be corrected while its original source was missing.
  const lines = text.split(/\r?\n/u);
  for (let index = lines.length - 1; index >= 0; index--) {
    const line = lines[index];
    if (!line.trim()) continue;
    try {
      await accept(line);
    } catch {
      console.warn(
        "Skipping observation on line",
        index + 1,
        "of",
        history + ".",
        "Check JSON, event ID, page and evidence.",
      );
    }
  }
  if (values.record) {
    const entry = await accept(read(0));
    if (entry) {
      // Separate a new record from an interrupted append without rewriting the old data.
      const separator = text && !text.endsWith("\n") ? "\n" : "";
      appendFileSync(history, separator + JSON.stringify(entry) + "\n", {
        mode: 0o600,
        flag: constants.O_WRONLY | constants.O_APPEND | constants.O_CREAT | constants.O_NOFOLLOW,
      });
      console.log("Saved observation.");
    } else console.log("Observation already recorded.");
  }
  for (const events of groups.values()) {
    if (events.size < 2) continue;
    const entries = [...events.values()];
    const { page, question, answer } = entries[0];
    const proposed = entries.every((e) => e.answer === answer) ? answer : "Conflicting answers. Verify before writing.";
    console.log(
      "Propose:",
      JSON.stringify({
        page,
        question,
        proposed,
        evidence: [...new Set(entries.map((e) => e.evidence))],
        occurrences: events.size,
      }),
    );
  }
}
for (const page of pages) {
  if ((await store.readMarkdown(page)).includes("<!-- openwiki: broken internal link")) {
    problem("Unresolved link reported by OpenWiki in " + page);
  }
}
if (errors) process.exitCode = 1;
