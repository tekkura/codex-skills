#!/usr/bin/env python3
"""Prepare a linked Git worktree from the current repository."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class WorktreeError(RuntimeError):
    pass


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worktree", required=True, help="Worktree path to create or reuse")
    parser.add_argument("--commit", required=True, help="Commit SHA or ref to check out")
    parser.add_argument("--task", required=True, help="Task name for lock metadata")
    parser.add_argument("--branch", default="", help="Optional branch name for branch mode")
    parser.add_argument(
        "--mode",
        choices=("detached", "branch"),
        default="detached",
        help="Checkout mode. Detached mode is for read-only review checkouts.",
    )
    return parser.parse_args()


def run(args: list[str], *, cwd: Path | None = None, check: bool = True) -> subprocess.CompletedProcess[str]:
    try:
        proc = subprocess.run(
            args,
            cwd=str(cwd) if cwd else None,
            capture_output=True,
            text=True,
        )
    except FileNotFoundError as exc:
        raise WorktreeError(f"Command not found: {args[0]}") from exc
    if check and proc.returncode != 0:
        stderr = proc.stderr.strip() or proc.stdout.strip()
        raise WorktreeError(f"Command failed ({' '.join(args)}): {stderr}")
    return proc


def git_path(path: str, repo_root: Path) -> Path:
    value = Path(path)
    if not value.is_absolute():
        value = repo_root / value
    return value.resolve()


def repo_state() -> dict[str, Path]:
    root = Path(run(["git", "rev-parse", "--show-toplevel"]).stdout.strip()).resolve()
    common_git_dir = git_path(run(["git", "rev-parse", "--git-common-dir"], cwd=root).stdout.strip(), root)
    return {"repo_root": root, "common_git_dir": common_git_dir}


def ensure_commit_exists(repo_root: Path, commit: str) -> str:
    proc = run(["git", "rev-parse", "--verify", f"{commit}^{{commit}}"], cwd=repo_root, check=False)
    if proc.returncode != 0:
        raise WorktreeError(f"Commit is not present in this repository: {commit}")
    return proc.stdout.strip()


def ensure_clean_worktree(worktree: Path, source_common_git_dir: Path) -> None:
    if not worktree.exists():
        return
    if not (worktree / ".git").exists():
        raise WorktreeError(f"Path exists but is not a Git worktree: {worktree}")
    worktree_common_git_dir = git_path(
        run(["git", "rev-parse", "--git-common-dir"], cwd=worktree).stdout.strip(),
        worktree,
    )
    if worktree_common_git_dir != source_common_git_dir:
        raise WorktreeError(
            f"Existing worktree belongs to a different repository: {worktree} "
            f"({worktree_common_git_dir} != {source_common_git_dir})"
        )
    status = run(["git", "status", "--porcelain"], cwd=worktree).stdout.strip()
    if status:
        raise WorktreeError(f"Worktree has uncommitted changes: {worktree}")


def lock_name(kind: str, identity: str) -> str:
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:24]
    safe = re.sub(r"[^A-Za-z0-9._-]+", "-", identity).strip("-")[:40]
    return f"{kind}-{safe}-{digest}" if safe else f"{kind}-{digest}"


def acquire_lock(common_git_dir: Path, kind: str, identity: str, metadata: dict[str, Any]) -> Path:
    locks_dir = common_git_dir / "codex" / "locks"
    locks_dir.mkdir(parents=True, exist_ok=True)
    lock_dir = locks_dir / lock_name(kind, identity)
    try:
        lock_dir.mkdir()
    except FileExistsError as exc:
        raise WorktreeError(f"{kind} lock is already held: {lock_dir}") from exc
    for key, value in metadata.items():
        (lock_dir / key).write_text(str(value), encoding="utf-8")
    return lock_dir


def release_locks(lock_dirs: list[Path]) -> None:
    for lock_dir in reversed(lock_dirs):
        shutil.rmtree(lock_dir, ignore_errors=True)


def add_or_update_worktree(
    repo_root: Path,
    common_git_dir: Path,
    worktree: Path,
    commit: str,
    mode: str,
    branch: str,
) -> None:
    if worktree.exists():
        ensure_clean_worktree(worktree, common_git_dir)
        if mode == "branch":
            run(["git", "switch", "-C", branch, commit], cwd=worktree)
        else:
            run(["git", "switch", "--detach", commit], cwd=worktree)
        return

    worktree.parent.mkdir(parents=True, exist_ok=True)
    if mode == "branch":
        if not branch:
            raise WorktreeError("--branch is required in branch mode")
        run(["git", "worktree", "add", "-B", branch, str(worktree), commit], cwd=repo_root)
    else:
        run(["git", "worktree", "add", "--detach", str(worktree), commit], cwd=repo_root)


def main() -> int:
    args = parse_args()
    locks: list[Path] = []
    try:
        if args.mode == "branch" and not args.branch:
            raise WorktreeError("--branch is required in branch mode")
        state = repo_state()
        repo_root = state["repo_root"]
        common_git_dir = state["common_git_dir"]
        worktree = Path(args.worktree).expanduser().resolve()
        commit = ensure_commit_exists(repo_root, args.commit)
        metadata = {
            "pid": os.getpid(),
            "cwd": os.getcwd(),
            "task": args.task,
            "branch": args.branch,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
        locks.append(acquire_lock(common_git_dir, "worktree", str(worktree), metadata))
        if args.mode == "branch":
            locks.append(acquire_lock(common_git_dir, "branch", args.branch, metadata))
        add_or_update_worktree(repo_root, common_git_dir, worktree, commit, args.mode, args.branch)
        head = run(["git", "rev-parse", "HEAD"], cwd=worktree).stdout.strip()
        if head != commit:
            raise WorktreeError(f"Worktree HEAD mismatch: expected {commit}, got {head}")
        print(
            json.dumps(
                {
                    "repo_root": str(repo_root),
                    "common_git_dir": str(common_git_dir),
                    "worktree": str(worktree),
                    "commit": commit,
                    "mode": args.mode,
                    "branch": args.branch,
                    "lock_paths": [str(path) for path in locks],
                    "lock_released": True,
                },
                indent=2,
                sort_keys=True,
            )
        )
        return 0
    except WorktreeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        release_locks(locks)


if __name__ == "__main__":
    sys.exit(main())
