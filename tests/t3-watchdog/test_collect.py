"""Tests for t3_watchdog.collect."""

from __future__ import annotations

import base64
import json
import sqlite3
import subprocess

from watchdog_test_helpers import create_synthetic_t3_db

from t3_watchdog import collect, config


def test_local_sqlite_and_normalize_snapshot(tmp_path):
    t3_home = tmp_path / "t3"
    db = create_synthetic_t3_db(
        t3_home / "userdata" / "statev2.sqlite",
        projects=[("p1", "service", str(tmp_path / "service"))],
        threads=[
            {
                "thread_id": "t1",
                "project_id": "p1",
                "title": "Build feature",
                "payload": {"branch": "feat/a", "settledAt": None},
            }
        ],
        runs=[
            {
                "run_id": "r1",
                "thread_id": "t1",
                "ordinal": 1,
                "status": "running",
                "payload": {"startedAt": "2026-01-01T00:00:00Z"},
            }
        ],
        item_counts={"t1": 42},
        pull_requests=[
            {
                "thread_id": "t1",
                "repository": "example/service",
                "number": 7,
                "url": "https://github.com/example/service/pull/7",
                "snapshot": {"headSha": "abc123", "behindBy": 2},
            }
        ],
        messages=[
            {"thread_id": "t1", "role": "user", "text": "Finish API"},
            {"thread_id": "t1", "role": "assistant", "text": "Working"},
        ],
        runtime_requests=[("t1", "pending", None)],
    )
    (t3_home / "userdata" / "environment-id").write_text(
        "env-local\n", encoding="utf-8"
    )
    (tmp_path / "service").mkdir()
    snap = collect.read_local_sqlite(t3_home)
    assert snap["ok"] is True
    assert snap["environment_id"] == "env-local"
    rows = collect.normalize_snapshot(
        snap,
        host_name="local",
        fallback_env_id="fallback",
        projects_by_slug={"example/service": str(tmp_path / "service")},
        fallback_project_path=str(tmp_path),
    )
    assert len(rows) == 1
    assert rows[0]["project"] == "example/service"
    assert rows[0]["item_count"] == 42
    assert rows[0]["pending_requests"] == 1
    assert rows[0]["goal_messages"] == ["Finish API"]
    assert db.is_file()


def test_schema_mismatch_and_cli_fallback(tmp_path, monkeypatch):
    t3_home = tmp_path / "t3"
    bad_db = t3_home / "userdata" / "statev2.sqlite"
    bad_db.parent.mkdir(parents=True)
    conn = sqlite3.connect(str(bad_db))
    conn.execute("CREATE TABLE projection_projects (project_id TEXT)")
    conn.commit()
    conn.close()
    res = collect.read_local_sqlite(t3_home)
    assert res["ok"] is False
    assert "missing_columns" in res["error"] or "missing_table" in res["error"]

    proj = tmp_path / "proj"
    proj.mkdir()
    fake_t3 = tmp_path / "t3-bin"
    fake_t3.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "thread" ] && [ "$2" = "list" ]; then\n'
        '  echo \'[{"threadId":"t9","title":"Runner","createdAt":"2026-01-01T00:00:00Z","updatedAt":"2026-01-01T00:01:00Z","pullRequests":[{"repository":"example/proj","number":1,"url":"u","snapshot":{}}]}]\'\n'
        "  exit 0\n"
        "fi\n"
        'if [ "$1" = "usage" ]; then\n'
        '  echo \'{"accounts":[{"driver":"p1","limits":{"windows":[{"remainingPercent":25,"resetsAt":"2026-01-02T00:00:00Z"}]}}],"readAt":"2026-01-01T00:00:00Z"}\'\n'
        "  exit 0\n"
        "fi\n"
        "exit 1\n",
        encoding="utf-8",
    )
    fake_t3.chmod(0o755)
    fb = collect.read_local_cli_fallback([str(proj)], "env-1", t3_bin=str(fake_t3))
    assert fb["ok"] is True
    assert fb["schema_degraded"] is True
    assert fb["threads"][0]["thread_id"] == "t9"

    monkeypatch.setenv("T3CODE_HOME", str(t3_home))
    cfg = config.default_config_copy()
    cfg["t3_bin"] = str(fake_t3)
    cfg["projects"] = {"example/proj": str(proj)}
    fleet = collect.collect_fleet(cfg)
    assert fleet["degraded_hosts"] == [fleet["local_host_name"]]
    assert fleet["quota"]["providers"]["p1"]["min_remaining_pct"] == 25.0


def test_peer_sqlite_uses_base64_and_shlex_quote(monkeypatch):
    seen_cmd: list[str] = []

    def fake_run(cmd, **kwargs):
        seen_cmd[:] = cmd
        assert "base64" in kwargs["input"]
        return subprocess.CompletedProcess(
            cmd,
            0,
            stdout=json.dumps({"ok": True, "environment_id": "env-p", "threads": []}),
            stderr="",
        )

    monkeypatch.setattr(collect.subprocess, "run", fake_run)
    out = collect.read_peer_sqlite(
        {"name": "worker-1", "ssh_host": "worker-1", "t3_home": "~/my t3"}
    )
    assert out["ok"] is True
    remote = seen_cmd[-1]
    assert "'~/my t3'" in remote
    encoded = remote.split()[-1]
    decoded = json.loads(base64.b64decode(encoded).decode("utf-8"))
    assert "projection_projects" in decoded

    def fake_fail(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 255, stdout="", stderr="err")

    monkeypatch.setattr(collect.subprocess, "run", fake_fail)
    assert collect.read_peer_sqlite({"ssh_host": "worker-1"})["error"] == "ssh_exit:255"
    assert collect.read_peer_sqlite({})["error"] == "missing_ssh_host"

    def fake_timeout(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, 1)

    monkeypatch.setattr(collect.subprocess, "run", fake_timeout)
    assert collect.read_peer_sqlite({"ssh_host": "worker-1"})["error"] == "ssh_timeout"


def test_capacity_command_and_stdlib_fallback(tmp_path):
    cap_bin = tmp_path / "cap"
    cap_bin.write_text(
        '#!/bin/sh\necho \'{"nodes":[{"host":"n1","online":true,"available":2.5}]}\'\n',
        encoding="utf-8",
    )
    cap_bin.chmod(0o755)
    cap = collect.read_capacity(capacity_command=[str(cap_bin)])
    assert cap["ok"] is True
    assert cap["nodes"][0]["available"] == 2.5

    local_cap = collect.read_capacity(local_host_name="example-host")
    assert local_cap["ok"] is True
    assert local_cap["nodes"][0]["is_local"] is True
    assert local_cap["nodes"][0]["host"] == "example-host"

    bad_cap = tmp_path / "bad-cap"
    bad_cap.write_text("#!/bin/sh\nexit 2\n", encoding="utf-8")
    bad_cap.chmod(0o755)
    assert collect.read_capacity(capacity_command=[str(bad_cap)])["ok"] is False
    bad_json_cap = tmp_path / "bad-json-cap"
    bad_json_cap.write_text("#!/bin/sh\necho 'nope'\n", encoding="utf-8")
    bad_json_cap.chmod(0o755)
    assert collect.read_capacity(capacity_command=[str(bad_json_cap)])["ok"] is False
    assert (
        collect.read_capacity(capacity_command=[str(tmp_path / "missing-cap")])["ok"]
        is False
    )
    assert collect.parse_usage_limits("not-json")["ok"] is False
    assert collect.read_quota_limits(t3_bin=str(tmp_path / "no-t3"))["ok"] is False


def test_collect_edge_cases_and_peers(tmp_path, monkeypatch):
    # Missing DB and missing CLI binary.
    assert collect.read_local_sqlite(tmp_path / "empty")["error"] == "missing_db"
    assert collect.find_t3_binary(str(tmp_path / "no-t3")) is None
    assert (
        collect.read_local_cli_fallback([], "env", t3_bin=str(tmp_path / "no-t3"))[
            "error"
        ]
        == "t3_cli_missing"
    )
    assert (
        collect.read_local_cli_fallback(
            [str(tmp_path / "absent")], "env", t3_bin="/bin/true"
        )["error"]
        == "no_accessible_projects"
    )

    # Project mapping variants: basename match, short match, workspace dir fallback, unknown.
    slug, path = collect._resolve_project_mapping(
        "/some/path/svc", "svc", [], {"org/svc": "/mapped/svc"}, "/fb"
    )
    assert (slug, path) == ("org/svc", "/mapped/svc")
    slug2, path2 = collect._resolve_project_mapping(
        "/some/path/app", "app", [], {"app": "/mapped/app"}, "/fb"
    )
    assert (slug2, path2) == ("app", "/mapped/app")
    slug3, path3 = collect._resolve_project_mapping(
        str(tmp_path),
        "t",
        [{"repository": "other/repo"}],
        {"repo": "/mapped/repo"},
        "/fb",
    )
    assert (slug3, path3) == ("other/repo", "/mapped/repo")
    slug4, path4 = collect._resolve_project_mapping(
        str(tmp_path), "t", [{"repository": "unmapped/thing"}], {}, "/fb"
    )
    assert (slug4, path4) == ("unmapped/thing", str(tmp_path))
    slug5, path5 = collect._resolve_project_mapping(
        "/does/not/exist/z", "z", [{"repository": "unmapped/z"}], {}, "/fb"
    )
    assert (slug5, path5) == ("unmapped/z", "/fb")

    # Peer collection: one ok, one degraded, plus payload.pullRequests & settledOverride.
    cfg = config.default_config_copy()
    cfg["t3_home"] = str(tmp_path / "missing-t3")
    cfg["t3_bin"] = str(tmp_path / "no-t3")
    cfg["peers"] = [
        {"name": "p-ok", "ssh_host": "p-ok", "environment_id": "e-ok"},
        {"name": "p-bad", "ssh_host": "p-bad", "environment_id": "e-bad"},
    ]

    def fake_peer(peer, timeout_s=15):
        if peer["name"] == "p-ok":
            return {
                "ok": True,
                "environment_id": "e-ok",
                "projects": [
                    {"project_id": "p1", "title": "svc", "workspace_root": "/w/svc"}
                ],
                "threads": [
                    {
                        "thread_id": "t-peer",
                        "project_id": "p1",
                        "title": "Peer runner",
                        "created_at": "2026-01-01T00:00:00Z",
                        "updated_at": "2026-01-01T00:01:00Z",
                        "archived_at": None,
                        "deleted_at": None,
                        "payload_json": json.dumps(
                            {
                                "settledOverride": "settled",
                                "pullRequests": [
                                    {
                                        "repository": "example/svc",
                                        "number": 2,
                                        "url": "u",
                                        "snapshot": {"state": "OPEN"},
                                    }
                                ],
                            }
                        ),
                    }
                ],
            }
        return {"ok": False, "error": "ssh_exit:255"}

    orig_read_peer = collect.read_peer_sqlite
    monkeypatch.setattr(collect, "read_peer_sqlite", fake_peer)
    fleet = collect.collect_fleet(cfg)
    assert fleet["host_status"]["p-ok"] == "ok"
    assert fleet["host_status"]["p-bad"] == "degraded:ssh_exit:255"
    assert fleet["threads"][0]["settled"] is True
    assert fleet["threads"][0]["pull_requests"][0]["number"] == 2

    monkeypatch.setattr(collect, "read_peer_sqlite", orig_read_peer)

    def raise_os(cmd, **kwargs):
        raise OSError(13, "denied")

    monkeypatch.setattr(collect.subprocess, "run", raise_os)
    assert collect.read_peer_sqlite({"ssh_host": "h"})["error"] == "ssh_os_error:13"

    def bad_json(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 0, stdout="not-json", stderr="")

    monkeypatch.setattr(collect.subprocess, "run", bad_json)
    assert collect.read_peer_sqlite({"ssh_host": "h"})["error"] == "invalid_json"


def test_git_origin_slug_head_linked_pr_and_env_id(tmp_path, monkeypatch):
    # Regular repo .git/config (HTTPS and SSH URLs) plus worktree .git file.
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".git" / "config").write_text(
        '[remote "origin"]\n\turl = git@github.com:ExampleOrg/Service.git\n',
        encoding="utf-8",
    )
    assert collect._git_origin_slug(str(repo)) == "exampleorg/service"
    slug, path = collect._resolve_project_mapping(str(repo), "svc", [], {}, "/fb")
    assert (slug, path) == ("exampleorg/service", str(repo))

    wt = tmp_path / "wt"
    wt.mkdir()
    gitdir = repo / ".git" / "worktrees" / "wt"
    gitdir.mkdir(parents=True)
    (gitdir / "commondir").write_text("../..\n", encoding="utf-8")
    (wt / ".git").write_text(f"gitdir: {gitdir}\n", encoding="utf-8")
    assert collect._git_origin_slug(str(wt)) == "exampleorg/service"

    # Singular linkedPullRequest is preserved when pullRequests list is absent.
    rows = collect.normalize_snapshot(
        {
            "environment_id": "env-1",
            "projects": [
                {"project_id": "p1", "title": "svc", "workspace_root": str(repo)}
            ],
            "threads": [
                {
                    "thread_id": "t-link",
                    "project_id": "p1",
                    "title": "Linked",
                    "created_at": "2026-01-01T00:00:00Z",
                    "updated_at": "2026-01-01T00:01:00Z",
                    "payload_json": json.dumps(
                        {
                            "linkedPullRequest": {
                                "repository": "example/linked",
                                "number": 42,
                                "url": "https://github.com/example/linked/pull/42",
                                "snapshot": {"state": "OPEN"},
                            }
                        }
                    ),
                }
            ],
            "git_heads": {"t-link": {"sha": "deadbeef", "at": "2026-01-01T00:00:30Z"}},
        },
        host_name="local",
        fallback_env_id="fallback",
        projects_by_slug={},
        fallback_project_path="/fb",
    )
    assert rows[0]["project"] == "example/linked"
    assert rows[0]["pull_requests"][0]["number"] == 42
    assert rows[0]["head_commit_sha"] == "deadbeef"

    # CLI fallback uses environment-id file when available and skips archived SQL runs.
    t3_home = tmp_path / "t3-fb"
    create_synthetic_t3_db(
        t3_home / "userdata" / "statev2.sqlite",
        projects=[("p1", "svc", str(repo))],
        threads=[
            {"thread_id": "open-1", "project_id": "p1", "title": "Open"},
            {
                "thread_id": "arch-1",
                "project_id": "p1",
                "title": "Archived",
                "archived_at": "2026-01-01T00:00:00Z",
            },
        ],
        runs=[
            {"run_id": "r-open", "thread_id": "open-1", "status": "completed"},
            {"run_id": "r-arch", "thread_id": "arch-1", "status": "completed"},
        ],
    )
    (t3_home / "userdata" / "environment-id").write_text("env-real\n", encoding="utf-8")
    snap = collect.read_local_sqlite(t3_home)
    assert list(snap["runs"].keys()) == ["open-1"]

    # Relative t3_bin resolves via Path.resolve().
    rel_t3 = tmp_path / "rel-t3"
    rel_t3.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    rel_t3.chmod(0o755)
    monkeypatch.chdir(tmp_path)
    assert collect.find_t3_binary("./rel-t3") == str(rel_t3.resolve())

    # CLI fallback passes T3CODE_HOME and preserves environment-id.
    cfg = config.default_config_copy()
    cfg["t3_home"] = str(t3_home)
    cfg["t3_bin"] = str(rel_t3)
    (t3_home / "userdata" / "statev2.sqlite").unlink()
    captured: dict = {}

    def fake_fb(paths, env_id, t3_bin=None, t3_home=None):
        captured["env_id"] = env_id
        captured["t3_home"] = t3_home
        return {"ok": True, "schema_degraded": True, "projects": [], "threads": []}

    monkeypatch.setattr(collect, "read_local_cli_fallback", fake_fb)
    collect.collect_fleet(cfg)
    assert captured["env_id"] == "env-real"
    assert captured["t3_home"] == t3_home

    # _read_git_head reads SHA + timestamp from a real temp git repo, and None otherwise.
    assert collect._read_git_head(str(tmp_path / "missing-dir")) == (None, None)
    assert collect._read_git_head(str(tmp_path)) == (None, None)
    real_repo = tmp_path / "real-repo"
    real_repo.mkdir()
    subprocess.run(["git", "-C", str(real_repo), "init", "-q"], check=True)
    subprocess.run(
        ["git", "-C", str(real_repo), "config", "user.email", "dev@example.com"],
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(real_repo), "config", "user.name", "Example"],
        check=True,
    )
    (real_repo / "a.txt").write_text("hi\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(real_repo), "add", "a.txt"], check=True)
    subprocess.run(
        ["git", "-C", str(real_repo), "commit", "-q", "-m", "init"], check=True
    )
    sha, ctime = collect._read_git_head(str(real_repo))
    assert sha is not None and len(sha) == 40
    assert ctime is not None
    # read_local_sqlite attaches git_heads when thread workspace_root is a real repo.
    t3_git = tmp_path / "t3-git"
    create_synthetic_t3_db(
        t3_git / "userdata" / "statev2.sqlite",
        projects=[("pg", "gitproj", str(real_repo))],
        threads=[{"thread_id": "tg", "project_id": "pg", "title": "Git thread"}],
    )
    assert collect.read_local_sqlite(t3_git)["git_heads"]["tg"]["sha"] == sha
    # Bad .git file returns empty slug cleanly.
    bad_wt = tmp_path / "bad-wt"
    bad_wt.mkdir()
    (bad_wt / ".git").write_text("not-a-gitdir\n", encoding="utf-8")
    assert collect._git_origin_slug(str(bad_wt)) == ""

    # F5 & F6: Deleted worktree does not borrow workspace_root HEAD, and shared checkouts probe git once.
    head_calls: list[str] = []
    orig_head = collect._read_git_head

    def counting_head(p: str):
        head_calls.append(p)
        return orig_head(p)

    monkeypatch.setattr(collect, "_read_git_head", counting_head)
    t3_cache = tmp_path / "t3-cache"
    create_synthetic_t3_db(
        t3_cache / "userdata" / "statev2.sqlite",
        projects=[("pg", "gitproj", str(real_repo))],
        threads=[
            {"thread_id": "t-s1", "project_id": "pg", "title": "Shared 1"},
            {"thread_id": "t-s2", "project_id": "pg", "title": "Shared 2"},
            {
                "thread_id": "t-gone-wt",
                "project_id": "pg",
                "title": "Deleted worktree",
                "payload": {"worktreePath": str(tmp_path / "deleted-wt")},
            },
        ],
    )
    cached_snap = collect.read_local_sqlite(t3_cache)
    assert head_calls == [str(real_repo)]
    assert "t-s1" in cached_snap["git_heads"]
    assert "t-s2" in cached_snap["git_heads"]
    assert "t-gone-wt" not in cached_snap["git_heads"]

    # F7: Remote origin_slugs resolve canonical repo even when peer path is absent locally.
    remote_rows = collect.normalize_snapshot(
        {
            "environment_id": "env-peer",
            "projects": [
                {
                    "project_id": "rp",
                    "title": "svc",
                    "workspace_root": "/remote/only/svc",
                }
            ],
            "origin_slugs": {"rp": "exampleorg/svc"},
            "threads": [{"thread_id": "rt1", "project_id": "rp", "title": "Peer"}],
        },
        host_name="peer-1",
        fallback_env_id="env-peer",
        projects_by_slug={},
        fallback_project_path="/fb",
    )
    assert remote_rows[0]["project"] == "exampleorg/svc"

    # Relative gitdir without commondir falls back to gitdir/config.
    rel_wt = tmp_path / "rel-wt"
    rel_wt.mkdir()
    rel_gitdir = tmp_path / "rel-gitdir"
    rel_gitdir.mkdir()
    (rel_gitdir / "config").write_text(
        '[remote "origin"]\n\turl = https://github.com/ExampleOrg/RelRepo.git\n',
        encoding="utf-8",
    )
    (rel_wt / ".git").write_text("gitdir: ../rel-gitdir\n", encoding="utf-8")
    assert collect._git_origin_slug(str(rel_wt)) == "exampleorg/relrepo"

    # F1: PermissionError on .git metadata returns empty slug without crashing snapshot.
    orig_is_dir = collect.Path.is_dir

    def denied_git(self):
        if self.name == ".git":
            raise PermissionError("denied")
        return orig_is_dir(self)

    monkeypatch.setattr(collect.Path, "is_dir", denied_git)
    assert collect._git_origin_slug(str(real_repo)) == ""
