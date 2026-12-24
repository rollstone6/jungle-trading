#!/usr/bin/env python3
"""供部署任务调用。只检查或快进 main，绝不清理工作树、重启服务或自动回滚。"""
import argparse
import http.client
import os
from pathlib import Path
import subprocess
import sys
import time
from urllib.parse import urlsplit


class Blocked(Exception):
    pass


def update(repo: Path, apply: bool, expected: str | None):
    # Git 钩子等调用方可能遗留仓库路径变量，其优先级高于 git -C。
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE",
                "GIT_OBJECT_DIRECTORY", "GIT_NAMESPACE", "GIT_QUARANTINE_PATH"):
        if key in os.environ:
            raise Blocked(f"检测到 {key}，请在独立的部署环境中执行")

    def git(*args):
        try:
            return subprocess.run(
                ["git", "-C", str(repo), *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                check=True, timeout=120, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
            ).stdout
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
            # 远端报错中可能包含仓库访问凭据。
            raise Blocked(f"git {args[0]} 未成功，停止部署") from exc

    def paths(*args):
        return {os.fsdecode(p) for p in git(*args).split(b"\0") if p}

    if (not (repo / ".git").exists()
            or Path(os.fsdecode(git("rev-parse", "--show-toplevel").removesuffix(b"\n"))).resolve() != repo):
        raise Blocked("--repo 必须指定 Git 工作树根目录")
    if git("symbolic-ref", "--short", "HEAD").strip() != b"main":
        raise Blocked("当前分支不是 main")

    before = git("rev-parse", "--verify", "HEAD").strip().decode()
    # 只有本次显式拉取成功，才读取对应的远端分支。不要退回旧的本地缓存。
    git("fetch", "--no-tags", "--no-recurse-submodules", "origin",
        "refs/heads/main:refs/remotes/origin/main")
    target = git("rev-parse", "--verify", "refs/remotes/origin/main^{commit}").strip().decode()
    if expected is not None and target != expected:
        raise Blocked("远端 main 与指定的提交不符，请重新核对")
    if git("merge-base", before, target).strip().decode() != before:
        raise Blocked("无法快进到远端 main，请核对本地历史")

    dirty = paths("diff", "--name-only", "-z", "HEAD", "--")
    dirty.update(paths("diff", "--cached", "--name-only", "-z", "HEAD", "--"))
    tracked = paths("ls-tree", "-rz", "--name-only", before)
    incoming = paths("ls-tree", "-rz", "--name-only", target) - tracked
    conflicts = set()
    for name in incoming:
        # 包括 .gitignore 隐藏的文件、父路径被文件占用及失效的符号链接。
        entry = repo
        for part in Path(name).parts:
            entry = entry / part
            relative = str(entry.relative_to(repo))
            if relative in tracked:
                # 目标树中已有其子路径，原跟踪文件将由 Git 移除。脏文件由上方 diff 拦截。
                break
            if entry.is_symlink() or (entry.exists() and not entry.is_dir()):
                conflicts.add(relative)
                break
            if relative == name and entry.is_dir():
                if any(old.startswith(name + "/") for old in tracked):
                    # 跟踪目录改成文件。只阻止本地额外内容，不使用排除规则以免漏掉忽略文件。
                    conflicts.update(paths("ls-files", "--others", "-z", "--", f":(literal){name}/"))
                else:
                    conflicts.add(name)

    if not apply:
        others = paths("ls-files", "--others", "--exclude-standard", "-z") - conflicts
        if others:
            print(f"其他未跟踪文件 {len(others)} 项，需核对来源", file=sys.stderr)
            for path in sorted(others):
                print(f"  {path!r}", file=sys.stderr)
    for reason, files in (("本地修改", dirty), ("路径冲突", conflicts)):
        if files:
            print(f"{reason} {len(files)} 项", file=sys.stderr)
            for path in sorted(files):
                print(f"  {path!r}", file=sys.stderr)
    if dirty or conflicts:
        raise Blocked("请先备份并核对上述文件，未更新工作树")
    if apply and target != before:
        if (git("symbolic-ref", "--short", "HEAD").strip() != b"main"
                or git("rev-parse", "--verify", "HEAD").strip().decode() != before):
            raise Blocked("检查期间本地提交已改变")
        git("merge", "--ff-only", "--no-autostash", "--no-overwrite-ignore", target)
        if git("rev-parse", "--verify", "HEAD").strip().decode() != target:
            raise Blocked("更新后 HEAD 与目标不符")
    print(target)


def health(url: str):
    base = urlsplit(url)
    if (base.scheme not in ("http", "https") or not base.hostname or base.username is not None
            or base.query or base.fragment or base.path not in ("", "/")):
        raise Blocked("请提供无凭据、无查询参数的站点根地址")
    connection = http.client.HTTPSConnection if base.scheme == "https" else http.client.HTTPConnection

    def get(path):
        conn = connection(base.hostname, base.port, timeout=5)
        try:
            conn.request("GET", path, headers={"Accept": "text/html", "Cache-Control": "no-cache"})
            response = conn.getresponse()
            return response.status, response.getheader("Location"), response.read(65536)
        finally:
            conn.close()

    # 不跟随任意跳转。独立验证入口与登录页，无需读取或提交站点口令。
    status, location, _ = get("/")
    if status != 303 or location != "/login":
        raise Blocked(f"首页 HTTP {status}，预期 303 跳转到 /login")
    status, _, body = get("/login")
    if status != 200 or not all(tag in body for tag in (
            b'action="/login"', b'name="username"', b'type="password"')):
        raise Blocked(f"登录页 HTTP {status}，未取得预期登录表单")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name, help_text in (("check", "拉取并预检，不改工作树"), ("sync", "预检后快进 main")):
        cmd = commands.add_parser(name, help=help_text)
        cmd.add_argument("--repo", type=Path, required=True)
        cmd.add_argument("--expected", help="仅接受指定的完整提交 SHA")
    probe = commands.add_parser("health", help="匿名验证首页和登录表单")
    probe.add_argument("--url", default="http://127.0.0.1:8090")
    probe.add_argument("--attempts", type=int, default=1)
    args = parser.parse_args()
    if args.command != "health":
        update(args.repo.resolve(), args.command == "sync", args.expected)
        return
    if not 1 <= args.attempts <= 30:
        parser.error("--attempts 应在 1 至 30 之间")
    for attempt in range(args.attempts):
        try:
            health(args.url)
            print("首页 303 → /login，登录表单 200")
            return
        except (Blocked, OSError, http.client.HTTPException):
            if attempt + 1 == args.attempts:
                raise
            time.sleep(1)


if __name__ == "__main__":
    try:
        main()
    except (Blocked, OSError, ValueError, http.client.HTTPException) as error:
        print(f"检查失败，停止部署。{error}", file=sys.stderr)
        sys.exit(1)
