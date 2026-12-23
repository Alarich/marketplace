import shutil
import subprocess
from pathlib import Path
from runpy import run_path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def privacy_prompt():
    review = run_path(str(ROOT / "devtools" / "pi-pii-review.d" / "10-review"))
    return " ".join(review["PROMPT"].casefold().split())


def test_prompt_limits_public_owner_exception():
    prompt = privacy_prompt()

    # Check the allowance separately from both sets of detection instructions.
    detection, allowance = prompt.split("allow the exact", 1)
    allowance, guard = allowance.split("keep flagging", 1)
    guard, _ = guard.split("output exactly", 1)

    for term in (
        "public github handle `alarich`",
        "marketplace owner metadata",
        "author metadata",
        "license attribution",
        "`github.com/alarich`",
        "`github.com/alarich/marketplace`",
        "`alarich/marketplace`",
        "marketplace install",
        "https://docs.github.com/en/rest/",
        "https://docs.gitlab.com/api/",
    ):
        assert term in allowance
    for term in ("personal names", "hostnames", "credentials", "archive mirrors"):
        assert term in detection
    for term in (
        "private usernames",
        "unrelated paths",
        "email",
        "credentials",
        "allowed handle",
    ):
        assert term in guard


def test_prompt_limits_published_citation_and_email_exceptions():
    prompt = privacy_prompt()
    _, exceptions = prompt.split("allow published academic citations", 1)
    exceptions, _ = exceptions.split("output exactly", 1)

    for term in (
        "brysbaert (2019)",
        "dhakal et al. (2018)",
        "cite those works",
        "`noreply@anthropic.com`",
        "public service",
        "`git@github.com`",
        "ssh git endpoint",
        "https://api.tempo.io/4",
        "without exempting any worklog values, tenant urls or credentials",
        "synthetic example and test addresses",
        "`example.com`",
        "`example.org`",
        "`example.net`",
        "`.invalid`",
        "only to the matching reference or address",
        "surrounding content",
        "including synthetic fixture files",
        "same rules",
    ):
        assert term in exceptions


@pytest.mark.parametrize(
    ("stdout", "stderr", "expected"),
    [
        ("PII_REVIEW: PASS\n", "", 0),
        ("PII_REVIEW: FAIL\nPII_REVIEW: PASS\n", "", 1),
        ("The expected status is PII_REVIEW: PASS\n", "", 1),
        ("", "PII_REVIEW: PASS\n", 1),
    ],
)
def test_requires_first_stdout_line_as_verdict(monkeypatch, stdout, stderr, expected):
    main = run_path(str(ROOT / "devtools/pi-pii-review.d/10-review"))["main"]
    monkeypatch.setitem(main.__globals__, "staged_paths", lambda: ["sample.txt"])
    monkeypatch.setitem(
        main.__globals__, "build_content", lambda paths, limit: "sample"
    )
    monkeypatch.setitem(
        main.__globals__,
        "run_pi",
        lambda path: subprocess.CompletedProcess(["pi"], 0, stdout, stderr),
    )
    monkeypatch.setenv("PI_PII_MAX_BYTES", "invalid")
    assert main(["--max-bytes", "100"]) == expected


@pytest.mark.parametrize(
    ("status", "stdout"),
    [
        (0, "PII_REVIEW: PASS\nprivate_detail\n"),
        (
            0,
            "PII_REVIEW: FAIL\n- `a.txt`: credential\nb.txt: private_detail\n"
            "private_detail\n",
        ),
        (0, "private_detail\n"),
        (3, "private_detail\n"),
    ],
)
def test_model_words_are_never_printed(monkeypatch, capsys, status, stdout):
    main = run_path(str(ROOT / "devtools/pi-pii-review.d/10-review"))["main"]
    for name, fake in (
        ("staged_paths", lambda: ["a.txt", "b.txt"]),
        ("build_content", lambda paths, limit: "sample"),
        (
            "run_pi",
            lambda path: subprocess.CompletedProcess(
                ["pi"], status, stdout, "private_detail"
            ),
        ),
    ):
        monkeypatch.setitem(main.__globals__, name, fake)
    assert main(["--max-bytes", "100"]) == (0 if "PASS" in stdout else 1)
    captured = capsys.readouterr()
    assert "private_detail" not in captured.out + captured.err
    if "FAIL" in stdout:
        assert "a.txt: credential" in captured.err
        assert "b.txt: flagged" in captured.err
        assert "1 line(s)" in captured.err


def test_staged_path_with_non_utf8_bytes(monkeypatch):
    build = run_path(str(ROOT / "devtools/pi-pii-review.d/10-review"))["build_content"]
    monkeypatch.setitem(build.__globals__, "staged_blob", lambda path, limit: b"sample")
    assert (
        build(["sample\udcff.txt"], 100)
        == r"--- FILE: sample\udcff.txt ---" + "\nsample"
    )


def test_pi_deadline_reports_no_verdict(monkeypatch, tmp_path):
    run_pi = run_path(str(ROOT / "devtools/pi-pii-review.d/10-review"))["run_pi"]
    monkeypatch.setattr(shutil, "which", lambda program: "/path/to/pi")

    def stalled(args, *, timeout, **kwargs):
        assert timeout == 120
        raise subprocess.TimeoutExpired(args, timeout)

    monkeypatch.setattr(subprocess, "run", stalled)
    with pytest.raises(SystemExit, match="120-second deadline.*no verdict"):
        run_pi(tmp_path / "prompt.md")


def test_staged_type_change_reviews_the_new_contents(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    subprocess.run(["git", "init", "-q"], check=True)
    file = tmp_path / "example.txt"
    file.symlink_to("old-target")
    subprocess.run(["git", "add", "example.txt"], check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Example",
            "-c",
            "user.email=dev@example.com",
            "-c",
            "core.hooksPath=/dev/null",
            "commit",
            "-qm",
            "Initial",
        ],
        check=True,
    )
    file.unlink()
    file.write_text("changed type")
    subprocess.run(["git", "add", "example.txt"], check=True)
    review = run_path(str(ROOT / "devtools/pi-pii-review.d/10-review"))
    paths = review["staged_paths"]()
    assert paths == ["example.txt"]
    assert "changed type" in review["build_content"](paths, 100)


def test_skipped_binary_paths_count_toward_limit(monkeypatch):
    build = run_path(str(ROOT / "devtools/pi-pii-review.d/10-review"))["build_content"]
    monkeypatch.setitem(build.__globals__, "staged_blob", lambda path, limit: None)
    with pytest.raises(SystemExit, match="nothing sent"):
        build(["x" * 100], 50)


def test_unreadable_staged_blob_aborts(monkeypatch, tmp_path):
    blob = run_path(str(ROOT / "devtools/pi-pii-review.d/10-review"))["staged_blob"]
    monkeypatch.chdir(tmp_path)
    subprocess.run(["git", "init", "-q"], check=True)
    with pytest.raises(SystemExit, match="cannot read staged blob"):
        blob("example.txt", 100)


def test_stage_zero_prefix_and_gitlink(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    subprocess.run(["git", "init", "-q"], check=True)
    for name in ("item", "0:item"):
        Path(name).write_text(name)
        subprocess.run(["git", "add", "--", name], check=True)
    subprocess.run(
        [
            "git",
            "update-index",
            "--add",
            "--cacheinfo",
            f"160000,{'1' * 40},example-module",
        ],
        check=True,
    )
    review = run_path(str(ROOT / "devtools/pi-pii-review.d/10-review"))
    paths = review["staged_paths"]()
    assert paths == ["0:item", "item"]
    assert "--- FILE: 0:item ---\n0:item" in review["build_content"](paths, 200)


def test_staged_blob_read_has_an_early_byte_limit(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    subprocess.run(["git", "init", "-q"], check=True)
    Path("example").write_bytes(b"x" * 100_000)
    subprocess.run(["git", "add", "example"], check=True)
    blob = run_path(str(ROOT / "devtools/pi-pii-review.d/10-review"))["staged_blob"]
    with pytest.raises(SystemExit, match="nothing sent"):
        blob("example", 200)
