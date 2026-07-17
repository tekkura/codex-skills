#!/usr/bin/env python3
"""Post a reply to an existing GitHub PR review comment."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any


REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


class ReplyError(RuntimeError):
    pass


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, help="Repository in owner/name form")
    parser.add_argument("--pr-number", required=True, type=int, help="Pull request number")
    parser.add_argument("--comment-id", required=True, type=int, help="Review comment id to reply to")
    parser.add_argument("--body-file", required=True, help="Path to file containing the reply body")
    return parser.parse_args()


def run(args: list[str]) -> subprocess.CompletedProcess[str]:
    try:
        proc = subprocess.run(args, capture_output=True, text=True)
    except FileNotFoundError as exc:
        raise ReplyError(f"Command not found: {args[0]}") from exc
    if proc.returncode != 0:
        stderr = proc.stderr.strip() or proc.stdout.strip()
        raise ReplyError(f"Command failed ({' '.join(args)}): {stderr}")
    return proc


def validate_args(args: argparse.Namespace) -> None:
    if not REPO_RE.match(args.repo):
        raise ReplyError(f"Invalid repo; expected owner/name: {args.repo}")
    if args.pr_number <= 0:
        raise ReplyError("--pr-number must be positive")
    if args.comment_id <= 0:
        raise ReplyError("--comment-id must be positive")


def summarize_response(payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": payload.get("id"),
        "html_url": payload.get("html_url"),
        "in_reply_to_id": payload.get("in_reply_to_id"),
        "path": payload.get("path"),
        "line": payload.get("line"),
        "original_line": payload.get("original_line"),
    }


def main() -> int:
    args = parse_args()
    try:
        validate_args(args)
        body = Path(args.body_file).expanduser().read_text(encoding="utf-8")
        endpoint = f"repos/{args.repo}/pulls/{args.pr_number}/comments/{args.comment_id}/replies"
        proc = run(["gh", "api", "--method", "POST", endpoint, "-f", f"body={body}"])
        print(json.dumps(summarize_response(json.loads(proc.stdout)), indent=2, sort_keys=True))
        return 0
    except (OSError, json.JSONDecodeError, ReplyError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
