"""Exercise the deployment CLI against local Git repositories only."""
from pathlib import Path
import os
import subprocess
import sys

import pytest


GUARD = Path(__file__).resolve().parents[1] / "scripts" / "deploy_guard.py"


def git(repo, *args):
    return subprocess.check_output(["git", *args], cwd=repo, text=True).strip()


def commit(repo):
    git(repo, "add", ".")
    git(repo, "-c", "user.name=Tests", "-c", "user.email=tests@example.invalid",
        "commit", "-qm", "fixture")
    return git(repo, "rev-parse", "HEAD")


def guard(repo, command="sync", *options):
    assert GUARD.is_file()
    return subprocess.run([sys.executable, str(GUARD), command, "--repo", str(repo), *options],
                          capture_output=True, text=True, timeout=15)


@pytest.fixture
def repos(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "file")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    origin, live = tmp_path / "origin", tmp_path / "running copy"
    git(tmp_path, "init", "-q", "-b", "main", str(origin))
    (origin / ".gitignore").write_text(".env\n*.db\n*.bak\n")
    (origin / "app.py").write_text("old")
    commit(origin)
    git(tmp_path, "clone", "-q", str(origin), str(live))
    (origin / "app.py").write_text("new")
    commit(origin)
    return origin, live


def test_check_then_fast_forward_preserves_local_data(repos):
    origin, live = repos
    (live / ".env").write_text("local")
    (live / "positions.db").write_bytes(b"database")
    before = git(live, "rev-parse", "HEAD")
    check = guard(live, "check")
    assert check.returncode == 0, check.stderr
    assert git(live, "rev-parse", "HEAD") == before
    assert (live / "app.py").read_text() == "old"
    target = check.stdout.strip()
    assert target == git(origin, "rev-parse", "HEAD")
    sync = guard(live, "sync", "--expected", target)
    assert sync.returncode == 0, sync.stderr
    assert git(live, "rev-parse", "HEAD") == git(origin, "rev-parse", "HEAD")
    assert (live / "app.py").read_text() == "new"
    assert (live / ".env").read_text() == "local"
    assert (live / "positions.db").read_bytes() == b"database"


def test_sync_stops_if_origin_moves_after_check(repos):
    origin, live = repos
    before = git(live, "rev-parse", "HEAD")
    target = guard(live, "check").stdout.strip()
    assert target == git(origin, "rev-parse", "HEAD")
    (origin / "app.py").write_text("newer")
    commit(origin)
    assert guard(live, "sync", "--expected", target).returncode != 0
    assert git(live, "rev-parse", "HEAD") == before
    assert (live / "app.py").read_text() == "old"


def test_failed_fetch_never_applies_cached_remote_head(repos):
    origin, live = repos
    git(live, "fetch", "-q", "origin")
    before = git(live, "rev-parse", "HEAD")
    assert git(live, "rev-parse", "origin/main") != before
    origin.rename(origin.with_name("offline"))
    assert guard(live).returncode != 0
    assert git(live, "rev-parse", "HEAD") == before
    assert (live / "app.py").read_text() == "old"


def test_report_all_ten_collisions_without_removing_any_of_fourteen_files(repos):
    origin, live = repos
    files = [f"rollback {i:02d}.py" for i in range(14)]
    for name in files:
        (live / name).write_text("local")
    for name in files[:10]:
        (origin / name).write_text("incoming")
    commit(origin)
    for command in ("check", "sync"):
        result = guard(live, command)
        assert result.returncode != 0
        assert all(name in result.stderr for name in files[:10])
        if command == "check":
            assert all(name in result.stderr for name in files[10:])
        assert all((live / name).read_text() == "local" for name in files)
        assert (live / "app.py").read_text() == "old"


def test_ignored_collision_is_not_overwritten(repos):
    origin, live = repos
    (origin / "local.bak").write_text("incoming")
    git(origin, "add", "-f", "local.bak")
    commit(origin)
    (live / "local.bak").write_text("local")
    assert guard(live).returncode != 0
    assert (live / "local.bak").read_text() == "local"
    assert (live / "app.py").read_text() == "old"


@pytest.mark.parametrize("state", ["modified", "staged", "diverged"])
def test_local_changes_block_sync(repos, state):
    _, live = repos
    (live / ".gitignore").write_text("local")
    if state == "staged":
        git(live, "add", ".gitignore")
    if state == "diverged":
        commit(live)
    before = git(live, "rev-parse", "HEAD")
    assert guard(live).returncode != 0
    assert git(live, "rev-parse", "HEAD") == before
    assert (live / ".gitignore").read_text() == "local"
    assert (live / "app.py").read_text() == "old"


def test_inherited_git_paths_cannot_redirect_sync(repos, tmp_path, monkeypatch):
    origin, live = repos
    other = tmp_path / "other"
    git(tmp_path, "clone", "-q", str(origin), str(other))
    (origin / "app.py").write_text("next")
    commit(origin)
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(other))
    result = guard(live)
    assert result.returncode != 0 and "GIT_DIR" in result.stderr
    assert (live / "app.py").read_text() == "old"
    assert (other / "app.py").read_text() == "new"


@pytest.mark.parametrize("reverse, extra", [
    (False, None), (True, None), (True, "notes.txt"), (True, "private.bak"),
])
def test_tracked_file_directory_transitions(repos, reverse, extra):
    origin, live = repos
    source, deployed = origin / "app.py", live / "app.py"
    source.unlink()
    source.mkdir()
    (source / "module.py").write_text("module")
    commit(origin)
    if reverse:
        git(live, "pull", "-q", "--ff-only", "origin", "main")
        (source / "module.py").unlink()
        source.rmdir()
        source.write_text("flat")
        commit(origin)
        if extra:
            (deployed / extra).write_text("local")

    before = git(live, "rev-parse", "HEAD")
    for command in ("check", "sync"):
        result = guard(live, command)
        if extra:
            assert result.returncode != 0
            assert (deployed / extra).read_text() == "local"
        else:
            assert result.returncode == 0, result.stderr
        if extra or command == "check":
            assert git(live, "rev-parse", "HEAD") == before
            assert ((deployed / "module.py").read_text() == "module" if reverse
                    else deployed.read_text() == "old")
        else:
            assert git(live, "rev-parse", "HEAD") == git(origin, "rev-parse", "HEAD")
            assert (deployed.read_text() == "flat" if reverse
                    else (deployed / "module.py").read_text() == "module")
