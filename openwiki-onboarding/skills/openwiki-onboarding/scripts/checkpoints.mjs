// One checkpoint file for each OpenWiki guide, such as openwiki/.pages/runtime/memory.json. OpenWiki itself knows only
// the combined .page-manifest.json, which every refresh edits, so parallel pull requests collided there. It exists only
// while a step runs.
import { existsSync, mkdirSync, readdirSync, readFileSync, renameSync, rmSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";

// The order in which OpenWiki 0.11.0 writes them. A fixed one keeps equal checkpoints equal byte for byte.
const FIELDS = ["gitHead", "sourceFingerprint", "pageVersion", "completedBy", "completedRunId"];

const manifestName = (directory) => `${directory}/.page-manifest.json`;
/** The checkpoint file of a guide, such as `/openwiki/runtime/memory.md`, from the top of the repository. */
export const checkpointName = (directory, page) => `${directory}/.pages${page.slice(directory.length + 1, -3)}.json`;
const format = (data) => JSON.stringify(data, null, 2) + "\n";

/** Write a file in one step, so that a stop in between leaves the old one and no half JSON that blocks every retry. */
function write(file, text) {
  writeFileSync(file + ".tmp", text);
  renameSync(file + ".tmp", file);
}

function parse(text, name) {
  try {
    return JSON.parse(text);
  } catch {
    throw Error(`${name} is not valid JSON`);
  }
}

function ordered(entry, page) {
  const unknown = Object.keys(entry).filter((field) => !FIELDS.includes(field));
  if (unknown.length) throw Error(`The checkpoint of ${page} has unknown fields: ${unknown.join(", ")}`);
  return Object.fromEntries(FIELDS.filter((field) => field in entry).map((field) => [field, entry[field]]));
}

function separateEntries(root, directory) {
  const folder = join(root, directory, ".pages");
  if (!existsSync(folder)) return {};
  const files = readdirSync(folder, { recursive: true }).filter((file) => file.endsWith(".json"));
  return Object.fromEntries(
    files.sort().map((file) => {
      const page = `/${directory}/${file.replaceAll("\\", "/").slice(0, -5)}.md`;
      return [page, parse(readFileSync(join(folder, file), "utf8"), checkpointName(directory, page))];
    }),
  );
}

/**
 * The checkpoint of each guide, and the separate files that belong to no guide. A joined file that a killed step or
 * OpenWiki's own tools left behind is newer: its entry wins, unless it does not match the claims of the guide.
 */
export function readCheckpoints(root, directory) {
  const own = separateEntries(root, directory);
  const file = join(root, manifestName(directory));
  const left = existsSync(file) ? parse(readFileSync(file, "utf8"), manifestName(directory)).pages : {};
  const claimed = (page) => {
    const claims = join(root, directory, ".claims", page.slice(directory.length + 2, -3) + ".json");
    return existsSync(claims) ? parse(readFileSync(claims, "utf8"), claims).pageVersion : undefined;
  };
  const pages = {};
  for (const page of [...new Set([own, left].flatMap(Object.keys))].sort()) {
    if (!existsSync(join(root, page))) continue;
    const version = claimed(page);
    const matching = [left, own].map((form) => form[page]).find((entry) => entry && entry.pageVersion === version);
    const entry = matching ?? own[page];
    if (entry) pages[page] = ordered(entry, page);
  }
  const orphans = Object.keys(own).filter((page) => !existsSync(join(root, page)));
  return { pages, orphans: orphans.map((page) => checkpointName(directory, page)) };
}

/** Write the combined manifest that OpenWiki expects. */
export function joinCheckpoints(root, directory) {
  const { pages } = readCheckpoints(root, directory);
  write(join(root, manifestName(directory)), format({ schemaVersion: 1, pages }));
}

// As long as no source changed, OpenWiki moves the commit of every guide to the newest one without a check of the guide.
// It works that out again each time. Saved, it would collide with the same move in another branch.
const onlyMoved = (entry, old) => ["pageVersion", "completedBy", "completedRunId"].every((f) => entry[f] === old[f]);

/** Write each newly checked entry of the joined manifest into its own file, and remove the manifest. */
export function splitCheckpoints(root, directory) {
  const { orphans } = readCheckpoints(root, directory);
  const own = separateEntries(root, directory);
  const manifest = join(root, manifestName(directory));
  const { pages } = parse(readFileSync(manifest, "utf8"), manifestName(directory));
  for (const [page, entry] of Object.entries(pages)) {
    if (own[page] && onlyMoved(entry, own[page])) continue;
    const file = join(root, checkpointName(directory, page));
    mkdirSync(dirname(file), { recursive: true });
    write(file, format(ordered(entry, page)));
  }
  // Only a deleted guide loses its file. One that is merely absent from the manifest keeps its last checkpoint.
  for (const name of orphans) rmSync(join(root, name));
  rmSync(manifest);
}
