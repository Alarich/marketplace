"""--changed leaves out only what a change cannot affect."""

import re


def chosen(result):
    assert result.returncode == 0, result.stdout + result.stderr
    return re.findall(r"^  ok    (\S+)", result.stdout, re.M)


def ready(repo):
    repo.item("10-src", inputs="src/ *.toml")
    repo.item("20-docs", inputs="docs/*.md")
    repo.write("src/a.py")
    repo.write("docs/a.md")
    repo.write("LICENSE")
    repo.commit()
    repo.git("switch", "-q", "-c", "work")


def test_uncommitted_new_committed_and_renamed_files_count(repo):
    ready(repo)
    assert "nothing was checked" in repo.validate("--changed").stdout
    repo.write("src/a.py", "y\n")
    assert chosen(repo.validate("--changed")) == ["10-src"]
    repo.commit()
    repo.write("docs/new.md")
    assert chosen(repo.validate("--changed")) == ["10-src", "20-docs"]
    repo.git("mv", "docs/a.md", "src/a.md")
    assert chosen(repo.validate("--changed")) == ["10-src", "20-docs"]


def test_item_without_inputs_always_runs(repo):
    ready(repo)
    repo.item("30-any")
    repo.commit()
    repo.git("branch", "-f", "main")
    repo.write("docs/a.md", "y\n")
    assert chosen(repo.validate("--changed")) == ["20-docs", "30-any"]


def test_a_file_that_nobody_reads_runs_everything(repo):
    ready(repo)
    repo.write("strange.bin")
    result = repo.validate("--changed")
    assert len(chosen(result)) == 3 and "no item names strange.bin" in result.stdout


def test_unchecked_files_run_nothing(repo):
    ready(repo)
    repo.write("LICENSE", "y\n")
    assert "nothing was checked" in repo.validate("--changed").stdout


def test_shared_files_run_everything(repo):
    ready(repo)
    settings = repo.root / "devtools/lib/inputs.txt"
    settings.write_text(settings.read_text() + "shared: pins.txt\n@code: src/\n")
    result = repo.validate("--changed")
    assert "devtools/lib/inputs.txt can affect every item" in result.stdout
    repo.commit()
    repo.git("branch", "-f", "main")
    repo.write("pins.txt")
    assert "pins.txt can affect every item" in repo.validate("--changed").stdout


def test_named_groups_of_inputs(repo):
    ready(repo)
    settings = repo.root / "devtools/lib/inputs.txt"
    settings.write_text(settings.read_text() + "@code: src/\n")
    repo.item("40-more", inputs="@code")
    repo.commit()
    repo.git("branch", "-f", "main")
    repo.write("src/a.py", "z\n")
    assert chosen(repo.validate("--changed")) == ["10-src", "40-more"]
    repo.item("40-more", inputs="@nothing")
    assert "has no group @nothing" in repo.validate("--changed").stderr


def test_without_git_everything_runs(repo):
    repo.item("10-src", inputs="src/")
    result = repo.validate("--changed")
    assert len(chosen(result)) == 2 and "not a Git repository" in result.stdout


def test_on_the_default_branch(repo, tmp_path):
    repo.item("10-src", inputs="src/")
    repo.write("src/a.py")
    repo.commit()
    assert "main has no remote" in repo.validate("--changed").stdout
    repo.write("src/a.py", "y\n")
    assert chosen(repo.validate("--changed")) == ["10-src"]
    repo.git("init", "-q", "--bare", str(tmp_path / "origin"))
    repo.git("remote", "add", "origin", str(tmp_path / "origin"))
    repo.git("push", "-q", "-u", "origin", "main")
    repo.commit()
    result = repo.validate("--changed")
    assert "the last push of main" in result.stdout and chosen(result) == ["10-src"]


def test_an_item_gets_only_the_files_it_reads(repo):
    ready(repo)
    repo.item(
        "10-src",
        'grep -qx src/b.py "$DEVTOOLS_CHANGED" && ! grep -q docs "$DEVTOOLS_CHANGED"',
        inputs="src/",
    )
    repo.commit()
    repo.git("branch", "-f", "main")
    repo.write("src/b.py")
    repo.write("docs/b.md")
    assert chosen(repo.validate("--changed")) == ["10-src", "20-docs"]


def test_an_input_wins_over_unchecked(repo):
    ready(repo)
    settings = repo.root / "devtools/lib/inputs.txt"
    settings.write_text(settings.read_text() + "unchecked: src/\n")
    repo.commit()
    repo.git("branch", "-f", "main")
    repo.write("src/a.py", "y\n")
    assert chosen(repo.validate("--changed")) == ["10-src"]


def test_untested_code_is_named_whether_or_not_items_run(repo):
    ready(repo)
    settings = repo.root / "devtools/lib/inputs.txt"
    settings.write_text(settings.read_text() + "untested: run.sh\n")
    repo.commit()
    repo.git("branch", "-f", "main")
    repo.write("run.sh")
    alone = repo.validate("--changed")
    assert alone.returncode == 0 and "ok" not in alone.stdout
    assert "nothing was checked" in alone.stdout
    assert "No check covers run.sh" in alone.stdout
    repo.write("src/a.py", "y\n")
    both = repo.validate("--changed")
    assert chosen(both) == ["10-src"] and "No check covers run.sh" in both.stdout


def test_a_star_works_in_a_folder_pattern(repo):
    ready(repo)
    repo.item("30-skills", inputs="*/skills/")
    repo.write("a/skills/x/one.md")
    repo.commit()
    repo.git("branch", "-f", "main")
    repo.write("a/skills/x/one.md", "y\n")
    assert chosen(repo.validate("--changed")) == ["30-skills"]


def test_stale_and_diverged_local_main_do_not_expand_the_change(repo):
    ready(repo)
    repo.write("docs/upstream.md")
    repo.commit()
    repo.git("update-ref", "refs/remotes/origin/main", "HEAD")
    repo.write("src/feature.py")
    repo.commit()
    for diverged in (False, True):
        if diverged:
            repo.git("switch", "-q", "main")
            repo.write("docs/local.md")
            repo.commit()
            repo.git("switch", "-q", "work")
        result = repo.validate("--changed")
        assert "merge base with origin/main" in result.stdout
        assert chosen(result) == ["10-src"]


def test_offline_without_tracking_ref_uses_local_main(repo):
    ready(repo)
    repo.git("remote", "add", "origin", "file:///missing")
    repo.write("src/feature.py")
    result = repo.validate("--changed")
    assert "merge base with main" in result.stdout
    assert chosen(result) == ["10-src"]


def test_unrelated_tracking_ref_runs_everything(repo):
    ready(repo)
    tree = repo.git("rev-parse", "HEAD^{tree}").strip()
    other = repo.git("commit-tree", tree, "-m", "unrelated").strip()
    repo.git("update-ref", "refs/remotes/origin/main", other)
    repo.write("src/feature.py")
    result = repo.validate("--changed")
    assert "cannot find a merge base with origin/main" in result.stdout
    assert chosen(result) == ["05-devtools", "10-src", "20-docs"]


def test_multiple_merge_bases_run_everything(repo):
    ready(repo)
    tree = repo.git("rev-parse", "HEAD^{tree}").strip()

    def commit(name, first, second):
        return repo.git(
            "commit-tree", tree, "-p", first, "-p", second, "-m", name
        ).strip()

    left = repo.git("commit-tree", tree, "-p", "HEAD", "-m", "left").strip()
    right = repo.git("commit-tree", tree, "-p", "HEAD", "-m", "right").strip()
    repo.git("update-ref", "refs/remotes/origin/main", commit("upstream", left, right))
    repo.git("update-ref", "HEAD", commit("feature", right, left))
    repo.write("src/feature.py")
    result = repo.validate("--changed")
    assert "no unique merge base" in result.stdout
    assert chosen(result) == ["05-devtools", "10-src", "20-docs"]
