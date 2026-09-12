#!/usr/bin/env python3
"""Remove gh-prs review artifacts and their linked Git worktree."""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path


REVIEW_DIR_RE = re.compile(r"^[A-Za-z0-9_.-]+-[A-Za-z0-9_.-]+-pr-[0-9]+$")


class CleanupError(RuntimeError):
    pass


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("review_dir", help="Path like tmp/gh-prs/<owner>-<repo>-pr-<number>")
    return parser.parse_args()


def run(args: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    try:
        proc = subprocess.run(args, cwd=cwd, capture_output=True, text=True)
    except FileNotFoundError as exc:
        raise CleanupError(f"Command not found: {args[0]}") from exc
    if proc.returncode != 0:
        stderr = proc.stderr.strip() or proc.stdout.strip()
        raise CleanupError(f"Command failed ({' '.join(args)}): {stderr}")
    return proc


def validate_review_dir(path: Path) -> None:
    if not path.exists():
        raise CleanupError(f"Review artifact directory does not exist: {path}")
    if not path.is_dir():
        raise CleanupError(f"Review artifact path is not a directory: {path}")
    if path.parent.name != "gh-prs" or path.parent.parent.name != "tmp":
        raise CleanupError(f"Refusing to remove path outside tmp/gh-prs: {path}")
    if not REVIEW_DIR_RE.match(path.name):
        raise CleanupError(f"Refusing to remove unexpected review directory name: {path.name}")


def ensure_worktree_clean(worktree: Path) -> None:
    proc = run(["git", "-C", str(worktree), "status", "--porcelain"])
    dirty = proc.stdout.strip()
    if dirty:
        raise CleanupError(
            "Refusing to remove dirty review worktree. Inspect or clean it first:\n"
            f"git -C {worktree} status --short\n\n"
            f"{dirty}"
        )


def main() -> int:
    args = parse_args()
    try:
        review_dir = Path(args.review_dir).expanduser().resolve()
        validate_review_dir(review_dir)
        worktree = review_dir / "worktree"
        removed_worktree = False
        preserved_reused_worktree = ""
        state_path = review_dir / "worktree_state.json"
        if state_path.exists():
            state = json.loads(state_path.read_text(encoding="utf-8"))
            if state.get("ownership") == "reused":
                preserved_reused_worktree = str(state.get("worktree") or "")

        if worktree.exists():
            ensure_worktree_clean(worktree)
            run(["git", "worktree", "remove", str(worktree)])
            removed_worktree = True

        shutil.rmtree(review_dir)
        print(f"removed_artifacts={review_dir}")
        print(f"removed_worktree={str(removed_worktree).lower()}")
        if preserved_reused_worktree:
            print(f"preserved_reused_worktree={preserved_reused_worktree}")
        return 0
    except (OSError, ValueError, CleanupError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
