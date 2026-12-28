"""在临时目录和隔离 Git 仓库验证数据维护的写入边界。"""
import os
import subprocess
import sys
import time

import pytest

from scripts import data_maintenance as dm


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "file")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "data").mkdir()
    return tmp_path


def cache(repo, name, age_days):
    path = repo / "data" / name
    path.write_text("{}")
    before = time.time() - age_days * 86400
    os.utime(path, (before, before))
    return path


def apply(repo, monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["data_maintenance.py", "--repo", str(repo), "--apply",
                                     "--backup-dir", str(repo / "backup"), *args])
    return dm.main()


def test_stale_warning_never_shortens_retention_or_removes_tracked_files(repo, monkeypatch):
    warm = cache(repo, "research_warm.json", 5)
    cold = cache(repo, "research_cold.json", 8)
    tracked = cache(repo, "research_tracked.json", 9)
    subprocess.run(["git", "-C", str(repo), "add", "--", "data/" + tracked.name], check=True)
    assert apply(repo, monkeypatch, "--max-age-days", "7", "--stale-days", "3") == 0
    assert warm.exists() and tracked.exists() and not cold.exists()
    assert (repo / "backup" / cold.name).read_text() == "{}"


def test_existing_backup_is_not_overwritten_and_cleanup_reports_failure(repo, monkeypatch):
    cold = cache(repo, "pipeline_result.json", 9)
    backup = repo / "backup" / cold.name
    backup.parent.mkdir()
    backup.write_text("original")
    assert apply(repo, monkeypatch) != 0
    assert cold.exists() and backup.read_text() == "original"


def test_replaced_cache_is_not_removed_after_audit(repo):
    target = cache(repo, "regime_scan.json", 9)
    rows = dm.audit(target.parent, repo, time.time(), 7, 7)
    new = repo / "temp.json"
    new.write_text("[]")
    new.replace(target)
    with pytest.raises(OSError, match="缓存已更新"):
        dm.clean_expired(rows, target.parent, repo / "backup", True)
    assert target.read_text() == "[]"


def test_commit_snapshots_only_includes_whitelisted_changes(repo, monkeypatch):
    def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()

    git("config", "user.name", "Tests")
    git("config", "user.email", "tests@example.invalid")
    changed = cache(repo, "etf_flow.json", 1)
    cache(repo, "etf_share_snap.json", 1)
    other = repo / "unrelated.txt"
    other.write_text("base")
    git("add", ".")
    git("commit", "-qm", "temporary fixture")
    changed.write_text('{"sample": 2}')
    other.write_text("unrelated staged work")
    git("add", "--", other.name)
    assert apply(repo, monkeypatch, "--commit-snapshots") == 0
    assert git("diff", "--name-only", "HEAD^", "HEAD") == "data/etf_flow.json"
    assert git("diff", "--cached", "--name-only") == other.name
    assert git("show", ":unrelated.txt") == "unrelated staged work"
    assert git("show", "HEAD:unrelated.txt") == "base"
    head = git("rev-parse", "HEAD")
    assert apply(repo, monkeypatch, "--commit-snapshots") == 0
    assert git("rev-parse", "HEAD") == head
