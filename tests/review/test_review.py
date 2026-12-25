"""Offline checks for the review plugin's packaged prompts."""

import re
import subprocess
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parents[2] / "review"
REVIEWER_TYPE = re.compile(r'"review:([a-z][a-z0-9-]*)"')
SKILL_REVIEWERS = {
    "review": set(),
    "review-hard": set(),
    "review-evaluate": set(),
    "review-and-repair": {
        "architect",
        "qa-engineer",
        "simplifier",
        "analyst",
        "ux-reviewer",
        "data-model",
        "api-design",
        "operations",
        "compat",
        "security",
        "plan-analyst",
        "spec-drift",
    },
}


def read_prompt(path):
    opening, frontmatter, body = path.read_text(encoding="utf-8").split("---\n", 2)
    assert not opening and body.strip(), path
    return frontmatter, body


def read_skill(skill):
    """The prompt with what it says about finding the target, for the skills that share it."""
    folder = PLUGIN / "skills" / skill
    _, body = read_prompt(folder / "SKILL.md")
    targets = folder / "references/targets.md"
    if targets.exists():
        assert "(references/targets.md)" in body
        body += targets.read_text(encoding="utf-8")
    return body


@pytest.mark.parametrize("name", ["targets.md", "grading.md", "links.md"])
def test_review_skills_share_their_references(name):
    one, hard = (
        PLUGIN / "skills" / skill / "references" / name
        for skill in ("review", "review-hard")
    )
    assert one.read_bytes() == hard.read_bytes()


@pytest.mark.parametrize("skill", SKILL_REVIEWERS)
def test_skill_links_resolve(skill):
    for page in (PLUGIN / "skills" / skill).rglob("*.md"):
        for link in re.findall(r"\]\((references/[^)#]+)", page.read_text("utf-8")):
            assert (PLUGIN / "skills" / skill / link).is_file(), (page, link)


@pytest.mark.parametrize("skill", SKILL_REVIEWERS)
def test_skill_resolves_named_reviewers(skill):
    skill_file = PLUGIN / "skills" / skill / "SKILL.md"
    frontmatter, body = read_prompt(skill_file)
    assert f"name: {skill}" in frontmatter.splitlines()

    names = set(REVIEWER_TYPE.findall(body))
    assert names == SKILL_REVIEWERS[skill]
    for name in sorted(names):
        agent = PLUGIN / "agents" / f"{name}.md"
        agent_frontmatter, _ = read_prompt(agent)
        assert f"name: {name}" in agent_frontmatter.splitlines(), agent
        assert re.search(r"^model: (opus|sonnet)$", agent_frontmatter, re.M), agent


def test_repair_links_to_packaged_reviewer_brief_and_output_template():
    skill_dir = PLUGIN / "skills" / "review-and-repair"
    _, body = read_prompt(skill_dir / "SKILL.md")
    links = set(re.findall(r"\]\((references/[^)]+)\)", body))
    assert {"references/agent-brief.md", "references/output-template.md"} <= links
    for link in sorted(links):
        assert (skill_dir / link).read_text(encoding="utf-8").strip(), link


@pytest.mark.parametrize("skill", ["review", "review-hard"])
def test_review_targets_are_kept_through_diff_resolution(skill):
    body = read_skill(skill)
    assert "gh pr diff <n> -R <repo>" in body
    assert "glab mr diff <n> -R <repo>" in body
    assert "git fetch --no-tags -- <request-repository> refs/heads/<target>" in body
    assert "git diff <base-sha>...<head-sha>" in body
    assert "git diff <base>...<branch>" in body
    assert "git merge-base <base> HEAD" in body


def test_repair_excludes_current_branch_when_choosing_its_diff_base():
    _, body = read_prompt(PLUGIN / "skills" / "review-and-repair" / "SKILL.md")
    branch_context = body.split("### 1.2 Branch context", 1)[1]
    exclusion = branch_context.index(
        "Exclude the current branch from every candidate set"
    )
    merge_base = branch_context.index("merge-base HEAD <candidate>")
    assert exclusion < merge_base


@pytest.mark.parametrize("skill", ["review", "review-hard"])
def test_review_truncated_merged_diff_uses_historical_base(skill):
    body = read_skill(skill)
    assert "git diff <recorded-base> <head-sha>" in body
    assert "git merge-base --is-ancestor <head-sha> <base-sha>" in body
    assert "full recovery was unavailable" in body


@pytest.mark.parametrize("skill", ["review", "review-hard", "review-and-repair"])
def test_review_branch_resolution_requires_source_repository(skill):
    body = read_skill(skill)
    assert "headRepositoryOwner" in body
    assert "source project ID" in body


@pytest.mark.parametrize("skill", ["review", "review-hard"])
def test_reviewers_receive_the_patch_with_deletions(skill):
    body = " ".join(read_skill(skill).split())
    assert "Give each reviewer the patch itself" in body
    assert "including deleted files and removed lines" in body


def git(repo, *args):
    return subprocess.check_output(
        [
            "git",
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "user.name=Example",
            "-c",
            "user.email=dev@example.com",
            "-c",
            "commit.gpgSign=false",
            "-C",
            str(repo),
            *args,
        ],
        text=True,
    )


def test_repair_uses_net_local_patch_and_shares_deleted_lines(tmp_path):
    _, body = read_prompt(PLUGIN / "skills/review-and-repair/SKILL.md")
    git(tmp_path, "init", "-q")
    cancelled = tmp_path / "restored.txt"
    cancelled.write_text("original\n")
    (tmp_path / "removed.txt").write_text("removed line\n")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "Base")
    base = git(tmp_path, "rev-parse", "HEAD").strip()
    git(tmp_path, "checkout", "-qb", "work")
    cancelled.write_text("temporary edit\n")
    git(tmp_path, "rm", "-q", "removed.txt")
    git(tmp_path, "add", "restored.txt")
    git(tmp_path, "commit", "-qm", "Branch work")
    cancelled.write_text("original\n")
    (tmp_path / "untracked.txt").write_text("fixture\n")

    assert "`<git> diff <merge-base> --`" in body
    patch = git(tmp_path, "diff", base, "--")
    assert "-removed line" in patch
    assert "restored.txt" not in patch
    assert "?? untracked.txt" in git(tmp_path, "status", "--short")
    agent_input = body.split("**All agents get:**", 1)[1].split("\n", 1)[0]
    assert (
        "relevant patch hunks, including deleted files and removed lines" in agent_input
    )


@pytest.mark.parametrize("skill", ["review", "review-hard", "review-and-repair"])
def test_staged_work_before_the_first_commit_can_be_reviewed(tmp_path, skill):
    body = read_skill(skill)
    command = re.search(r"`(?:<git>|git) (hash-object [^`]+)`", body)
    assert command, "no diff base for a repository without commits"
    git(tmp_path, "init", "-q")
    new_file = tmp_path / "new.txt"
    new_file.write_text("staged line\n")
    git(tmp_path, "add", ".")
    new_file.write_text("staged line\nlater edit\n")
    with pytest.raises(subprocess.CalledProcessError):
        git(tmp_path, "diff", "HEAD", "--")
    empty_tree = git(tmp_path, *command[1].split()).strip()
    patch = git(tmp_path, "diff", empty_tree, "--")
    assert "+staged line\n+later edit" in patch


@pytest.mark.parametrize("skill", ["review", "review-hard"])
def test_historical_request_diff_survives_merge(tmp_path, skill):
    body = read_skill(skill)
    git(tmp_path, "init", "-q")
    git(tmp_path, "checkout", "-qb", "main")
    old_file = tmp_path / "obsolete.txt"
    old_file.write_text("obsolete line\n")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "Base")
    base = git(tmp_path, "rev-parse", "HEAD").strip()
    git(tmp_path, "checkout", "-qb", "feature")
    git(tmp_path, "rm", "-q", old_file.name)
    git(tmp_path, "commit", "-qm", "Delete obsolete file")
    head = git(tmp_path, "rev-parse", "HEAD").strip()
    git(tmp_path, "checkout", "-q", "main")
    git(tmp_path, "merge", "-q", "--no-ff", "feature", "-m", "Merge feature")
    assert git(tmp_path, "diff", f"main...{head}") == ""
    assert "git diff <recorded-base> <head-sha>" in body
    assert "-obsolete line" in git(tmp_path, "diff", base, head)


def test_repair_uses_devtools_for_project_developer_commands():
    _, prompt = read_prompt(PLUGIN / "skills/review-and-repair/SKILL.md")
    template = (
        PLUGIN / "skills/review-and-repair/references/output-template.md"
    ).read_text(encoding="utf-8")
    assert "Run other repository developer commands only through `devtools/`." in prompt
    assert "use the command under `devtools/` named by" in prompt
    assert "discover `devtools/validate`" in prompt
    assert "no validator under `devtools/`" in template
    assert "bin/validate" not in prompt + template


def test_repair_parent_search_skips_branches_that_contain_head(tmp_path):
    _, body = read_prompt(PLUGIN / "skills/review-and-repair/SKILL.md")
    context = body.split("### 1.2 Branch context", 1)[1].split("### 1.3", 1)[0]
    test = re.search(r"`<git> (merge-base --is-ancestor HEAD) <candidate>`", context)
    assert test, "backup and stacked branches are not told apart from a parent"
    git(tmp_path, "init", "-q")
    git(tmp_path, "checkout", "-qb", "parent")
    git(tmp_path, "commit", "-qm", "Base", "--allow-empty")
    git(tmp_path, "checkout", "-qb", "work")
    git(tmp_path, "commit", "-qm", "Work", "--allow-empty")
    git(tmp_path, "branch", "backup")
    git(tmp_path, "checkout", "-qb", "child")
    git(tmp_path, "commit", "-qm", "Child", "--allow-empty")
    git(tmp_path, "checkout", "-q", "work")
    for name in ("backup", "child"):
        git(tmp_path, *test[1].split(), name)
    with pytest.raises(subprocess.CalledProcessError):
        git(tmp_path, *test[1].split(), "parent")


def test_repair_accepts_a_base_that_is_only_a_remote_branch():
    _, body = read_prompt(PLUGIN / "skills/review-and-repair/SKILL.md")
    context = body.split("### 1.2 Branch context", 1)[1].split("### 1.3", 1)[0]
    assert "as a remote-tracking one (such as `origin/main`)" in context
    assert "not reviewed because no parent branch was found" in context


def test_repair_checks_for_regression_before_fixing():
    _, body = read_prompt(PLUGIN / "skills/review-and-repair/SKILL.md")
    fixing = body.split("### Fixing", 1)[1].split("## Step 5", 1)[0]
    assert fixing.index("fix nothing in this round") < fixing.index("Auto-fix, applied")


@pytest.mark.parametrize("skill", ["review", "review-hard"])
def test_request_reviews_record_the_head_commit_for_complete_diffs(skill):
    body = " ".join(read_skill(skill).split())
    assert "also when the diff is complete" in body
    assert "record `<head-sha>` and `<base-sha>`" in body
    assert "`git show <head-sha>:<file>`" in body


@pytest.mark.parametrize("skill,count", [("review", "one"), ("review-hard", "three")])
def test_report_reviews_need_independent_reviewers(skill, count):
    _, body = read_prompt(PLUGIN / "skills" / skill / "SKILL.md")
    body = " ".join(body.split())
    assert f"Launch {count} independent reviewer" in body
    assert "If no independent subagent can start, report the review as blocked" in body


def test_repair_reviewers_can_start_in_every_client():
    body = read_skill("review-and-repair")
    assert body.count("### How to start a reviewer\n") == 1
    section = body.split("### How to start a reviewer\n", 1)[1].split("\n### ", 1)[0]
    for part in (
        "`<plugin root>/agents/<name>.md`",
        "two levels above this skill's real folder",
        "`review:<name>` is available",
        "Codex",
        "Copilot CLI",
        "no subagent tool",
    ):
        assert part in section, part
    assert "subagent_type" not in body
