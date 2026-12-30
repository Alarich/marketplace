// Model-free checks for an OpenWiki repository. Run at its Git root.
import { execFileSync } from "node:child_process";
import { appendFileSync, constants, existsSync, readFileSync } from "node:fs";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { parseArgs } from "node:util";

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
if (
  !pages.includes(paths.quickstartPage) ||
  JSON.parse(read(paths.directory + "/.last-update.json")).status !== "complete"
) {
  problem("Complete the native wiki update including quickstart");
}
for (const page of orphanPages) problem("Reconcile orphaned Claims for " + page);
const owners = new Map();
let count = 0;
for (const page of pages) {
  const record = persisted.get(page);
  if (!record?.claims.length || record.pageVersion !== (await store.hashPage(page)))
    problem("Reconcile page and Claims " + page);
  for (const claim of record?.claims ?? []) {
    count++;
    for (const { resource } of claim.evidence) {
      const file = resource.slice(7).split("#")[0];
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
  const base = git("rev-parse", "--verify", "--end-of-options", values.base + "^{commit}").trim();
  const changed = new Set([
    ...files("diff", "--name-only", "--no-renames", "-z", base, "--"),
    ...files("ls-files", "-z", "--others", "--exclude-standard", "--", "*.md"),
  ]);
  const lesson = (file) =>
    policy.lessons && file.startsWith(policy.lessons + "/") && file.endsWith(".md") && !file.endsWith("/README.md");
  const ids = (text) => Array.from(text.matchAll(/^## ([a-z0-9-]+)\s*$/gm), (match) => match[1]);
  // Lesson IDs survive a move, even an unstaged one that Git cannot yet recognize.
  const previous = new Set();
  if ([...changed].some(lesson)) {
    for (const file of files("ls-tree", "-r", "-z", "--name-only", base, "--", ":(literal)" + policy.lessons).filter(
      lesson,
    )) {
      for (const id of ids(git("cat-file", "blob", base + ":" + file))) previous.add(id);
    }
  }
  for (const file of changed) {
    if (owners.has(file)) console.log("Check", file, "against", ...[...owners.get(file)].sort());
    else if (!file.startsWith(paths.directory + "/") && file.endsWith(".md"))
      console.log("Review uncited document", file, "for new questions or changes to the full-text selection.");
    if (!lesson(file) || !existsSync(file)) continue;
    const current = await resolver.resolve("repo://" + file);
    if (!current) continue;
    const guides = await Promise.all([...(owners.get(file) ?? [])].map((page) => store.readMarkdown(page)));
    for (const id of ids(current.content)) {
      if (previous.has(id)) continue;
      const link = file + "#" + id;
      if (!guides.some((text) => text.includes(link + ")") || text.includes(link + ">"))) {
        console.log("Propose: turn", link, "into a troubleshooting question with a source link and regression case.");
      }
    }
  }
}

// Accept only deliberately prepared observations, never a transcript or telemetry export.
if (values.record && !values.observations) throw Error("Supply a private --observations file to record a discovery");
if (values.observations) {
  const groups = new Map();
  const history = values.observations;
  const text = values.record && !existsSync(history) ? "" : read(history);
  async function accept(line) {
    const { event, page, question, answer, evidence } = JSON.parse(line);
    if (
      !pages.includes(page) ||
      ![event, question, answer].every(
        (s) => typeof s === "string" && s.trim() && s.length <= 500 && !/[\r\n]/u.test(s),
      ) ||
      typeof evidence !== "string" ||
      !/^repo:\/\/.+#L\d+-L\d+$/u.test(evidence) ||
      !(await resolver.resolve(evidence))
    )
      throw Error("Invalid observation or evidence");
    const key = JSON.stringify([page, question.trim().toLowerCase().replace(/\s+/gu, " ")]);
    if (!groups.has(key)) groups.set(key, new Map());
    const events = groups.get(key);
    const entry = { event, page, question, answer, evidence };
    if (events.has(event)) {
      if (JSON.stringify(events.get(event)) !== JSON.stringify(entry)) throw Error("Conflicting observation ID");
      return null;
    }
    events.set(event, entry);
    return entry;
  }
  for (const [index, line] of text.split(/\r?\n/u).entries()) {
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
