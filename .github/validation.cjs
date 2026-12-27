const { execFileSync } = require("node:child_process");
const { createHash } = require("node:crypto");
const { readFileSync, writeFileSync } = require("node:fs");

// The checkout pins the toolchain. Also notice changes to the Linux runner before installing anything.
function environment() {
  const { RUNNER_OS, RUNNER_ARCH, ImageVersion } = process.env;
  const packages = execFileSync("dpkg-query", ["-W", "git", "python3", "bash", "libc6"]);
  return createHash("sha256")
    .update(JSON.stringify([RUNNER_OS, RUNNER_ARCH, ImageVersion]))
    .update(readFileSync("/etc/os-release"))
    .update(packages)
    .digest("hex")
    .slice(0, 24);
}

module.exports = async function validation({ github, context, core }) {
  const { eventName, payload, repo, sha, ref } = context;
  const repository = repo.owner + "/" + repo.repo;
  const git = (spec) => execFileSync("git", ["rev-parse", spec], { encoding: "utf8" }).trim();
  if (git("HEAD") !== sha) return;

  let pr, base;
  if (eventName === "pull_request") {
    pr = payload.pull_request;
    base = pr.base.sha;
    // A rerun may have stale event data. Check both parents of the tested merge.
    if (git("HEAD^1") !== base || git("HEAD^2") !== pr.head.sha) return;
  } else if (eventName === "push" && ref === "refs/heads/main" && !payload.forced) {
    base = payload.before;
    const { data } = await github.rest.repos.listPullRequestsAssociatedWithCommit({
      ...repo,
      commit_sha: sha,
      per_page: 2,
    });
    if (data.length !== 1) return;
    pr = data[0];
    if (!pr.merged_at || pr.merge_commit_sha !== sha) return;
  } else return;

  if (pr.base.ref !== "main" || pr.head.repo?.full_name !== repository) return;
  const name = `validated-pr-${pr.number}-${base}-${git("HEAD^{tree}")}-${environment()}`;
  if (eventName === "pull_request") {
    writeFileSync(process.env.RUNNER_TEMP + "/validation.txt", name + "\n");
    core.setOutput("marker", name);
    return;
  }

  const actions = github.rest.actions;
  const { data } = await actions.listArtifactsForRepo({ ...repo, name, per_page: 2 });
  if (data.total_count !== 1 || data.artifacts.length !== 1) return;
  const [artifact] = data.artifacts;
  const created = Date.parse(artifact.created_at);
  const age = Date.now() - created;
  if (artifact.name !== name || artifact.expired !== false || !(age >= 0 && age < 24 * 60 * 60 * 1000)) return;

  const { data: run } = await actions.getWorkflowRun({ ...repo, run_id: artifact.workflow_run.id });
  if (
    run.path !== ".github/workflows/validate.yml" ||
    run.event !== "pull_request" ||
    run.head_repository?.full_name !== repository ||
    run.head_sha !== pr.head.sha ||
    run.status !== "completed" ||
    run.conclusion !== "success" ||
    !(Date.parse(run.run_started_at) <= created)
  )
    return;

  await core.summary.addRaw(`Reusing validation of PR #${pr.number} from ${run.html_url}`).write();
  core.setOutput("passed", "true");
};
