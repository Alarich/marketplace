"""Offline checks for the review plugin's packaged prompts."""

import re
import subprocess
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parents[2] / "review"
SKILLS = ("review", "review-hard", "review-evaluate")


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


@pytest.mark.parametrize("skill", SKILLS)
def test_skill_links_resolve(skill):
    for page in (PLUGIN / "skills" / skill).rglob("*.md"):
        for link in re.findall(r"\]\((references/[^)#]+)", page.read_text("utf-8")):
            assert (PLUGIN / "skills" / skill / link).is_file(), (page, link)


def test_plugin_ships_exactly_the_documented_skills():
    folders = {path.parent.name for path in (PLUGIN / "skills").glob("*/SKILL.md")}
    assert folders == set(SKILLS)
    for skill in SKILLS:
        frontmatter, _ = read_prompt(PLUGIN / "skills" / skill / "SKILL.md")
        assert f"name: {skill}" in frontmatter.splitlines()


@pytest.mark.parametrize("skill", ["review", "review-hard"])
def test_review_targets_are_kept_through_diff_resolution(skill):
    body = read_skill(skill)
    assert "gh pr diff <n> -R <repo>" in body
    assert "glab mr diff <n> -R <repo>" in body
    assert "git fetch --no-tags -- <request-repository> refs/heads/<target>" in body
    assert "git diff <base-sha>...<head-sha>" in body
    assert "git diff <base>...<branch>" in body
    assert "git merge-base <base> HEAD" in body


@pytest.mark.parametrize("skill", ["review", "review-hard"])
def test_review_truncated_merged_diff_uses_historical_base(skill):
    body = read_skill(skill)
    assert "git diff <recorded-base> <head-sha>" in body
    assert "git merge-base --is-ancestor <head-sha> <base-sha>" in body
    assert "full recovery was unavailable" in body


@pytest.mark.parametrize("skill", ["review", "review-hard"])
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


@pytest.mark.parametrize("skill", ["review", "review-hard"])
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
