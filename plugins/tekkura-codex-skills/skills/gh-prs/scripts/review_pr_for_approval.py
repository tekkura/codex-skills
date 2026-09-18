#!/usr/bin/env python3
"""Build a read-only, decision-ready PR review report for approval.

This is the canonical existing-PR review entrypoint for the gh-prs skill. It
fetches GitHub state, prepares an isolated local checkout at the exact PR head,
builds the same review prompt/context used by the PR review workflow, and
writes concise report artifacts for the current agent to review before asking
the user for approval.
"""

from __future__ import annotations

import argparse
import base64
import difflib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


PR_URL_RE = re.compile(
    r"^https?://github\.com/(?P<owner>[^/]+)/(?P<repo>[^/]+)/pull/(?P<number>\d+)(?:/.*)?$"
)
HUNK_HEADER_RE = re.compile(r"^(@@ -\d+(?:,\d+)? \+\d+(?:,\d+)? @@)(?: .*)?$")
DEFAULT_CODEX_MODEL = "gpt-5.5"
SHARED_POLICY_REPOSITORY = "tekkura/.github"
SHARED_POLICY_REF = "main"
SCRIPT_DIR = Path(__file__).resolve().parent
SKILLS_DIR = SCRIPT_DIR.parent.parent
PREPARE_WORKTREE = SKILLS_DIR / "multi-agent-worktrees" / "scripts" / "prepare_worktree.py"


class ReportError(RuntimeError):
    pass


class AuthError(ReportError):
    pass


class RetryableEnvironmentError(ReportError):
    pass


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pr_url", help="GitHub pull request URL")
    parser.add_argument(
        "--out-dir",
        help="Directory for all PR review artifacts. Defaults to tmp/gh-prs/<owner>-<repo>-pr-<number>.",
    )
    parser.add_argument(
        "--worktree-root",
        help="Directory for PR checkout state. Defaults to <out-dir>/worktree.",
    )
    return parser.parse_args()


def parse_pr_url(pr_url: str) -> tuple[str, str, int]:
    match = PR_URL_RE.match(pr_url)
    if not match:
        raise ReportError(f"Unsupported PR URL: {pr_url}")
    return match.group("owner"), match.group("repo"), int(match.group("number"))


def default_out_dir(owner: str, repo: str, number: int) -> Path:
    return (Path.cwd() / "tmp" / "gh-prs" / f"{owner}-{repo}-pr-{number}").resolve()


def run(
    args: list[str],
    *,
    cwd: Path | None = None,
    input_text: str | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    try:
        proc = subprocess.run(
            args,
            cwd=str(cwd) if cwd else None,
            input=input_text,
            capture_output=True,
            text=True,
        )
    except FileNotFoundError as exc:
        raise ReportError(f"Command not found: {args[0]}") from exc
    if check and proc.returncode != 0:
        command = " ".join(args)
        stderr = proc.stderr.strip() or proc.stdout.strip()
        lower_stderr = stderr.lower()
        if any(token in lower_stderr for token in ("authentication", "not logged in", "oauth", "permission denied")):
            raise AuthError(f"Command failed ({command}): {stderr}")
        if any(
            token in lower_stderr
            for token in (
                "api.github.com",
                "check your internet connection",
                "connection",
                "could not resolve",
                "dns",
                "network",
                "sandbox",
                "timeout",
                "timed out",
            )
        ):
            raise RetryableEnvironmentError(f"Command failed ({command}): {stderr}")
        raise ReportError(f"Command failed ({command}): {stderr}")
    return proc


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, payload: Any) -> None:
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def write_json_atomic(path: Path, payload: Any) -> None:
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    write_json(temporary, payload)
    os.replace(temporary, path)


def publish_file(source: Path, destination: Path) -> None:
    temporary = destination.with_name(f".{destination.name}.{os.getpid()}.tmp")
    shutil.copy2(source, temporary)
    os.replace(temporary, destination)


def acquire_lock(lock_path: Path) -> int:
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError as exc:
        raise ReportError(f"PR worktree lock is already held: {lock_path}") from exc
    payload = {
        "pid": os.getpid(),
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    os.write(fd, json.dumps(payload, sort_keys=True).encode("utf-8"))
    os.write(fd, b"\n")
    return fd


def release_lock(lock_path: Path, fd: int | None) -> None:
    if fd is not None:
        os.close(fd)
    try:
        lock_path.unlink()
    except FileNotFoundError:
        pass


def fetch_context(pr_url: str, out_dir: Path) -> dict[str, Any]:
    context_dir = out_dir / "context"
    fetcher = SCRIPT_DIR / "fetch_pr_context.py"
    run(["python3", str(fetcher), pr_url, "--out-dir", str(context_dir)])
    return {
        "dir": context_dir,
        "manifest": read_json(context_dir / "manifest.json"),
        "pr": read_json(context_dir / "pr.json"),
        "summary": read_json(context_dir / "review_summary.json"),
        "review_threads": read_json(context_dir / "review_threads.json"),
        "diff": (context_dir / "pr.diff").read_text(encoding="utf-8"),
    }


def worktree_status(worktree: Path, ignored_root: Path | None = None) -> dict[str, Any]:
    proc = run(
        ["git", "status", "--porcelain=v1", "-z", "--untracked-files=all"],
        cwd=worktree,
    )
    entries = []
    fields = proc.stdout.split("\0")
    index = 0
    while index < len(fields):
        field = fields[index]
        index += 1
        if not field:
            continue
        code = field[:2]
        path = field[3:]
        if code[0] in {"R", "C"} or code[1] in {"R", "C"}:
            index += 1
        absolute_path = (worktree / path).absolute()
        may_ignore = ignored_root is not None and ignored_root != worktree and worktree in ignored_root.parents
        if may_ignore and (absolute_path == ignored_root or ignored_root in absolute_path.parents):
            continue
        entries.append(
            {
                "code": code,
                "path": path,
                "kind": "untracked" if code == "??" else "tracked",
            }
        )
    tracked = [entry for entry in entries if entry["kind"] == "tracked"]
    untracked = [entry for entry in entries if entry["kind"] == "untracked"]
    return {
        "classification": "tracked" if tracked else "untracked-only" if untracked else "clean",
        "tracked": tracked,
        "untracked": untracked,
        "requires_agent_assessment": bool(untracked),
    }


def format_status_entries(entries: list[dict[str, str]]) -> str:
    return "\n".join(f"  {entry['code']} {entry['path']}" for entry in entries)


def validate_worktree_status(worktree: Path, status: dict[str, Any]) -> None:
    tracked = status.get("tracked") or []
    if not tracked:
        return
    raise ReportError(
        f"Existing PR worktree has tracked changes and cannot represent the exact PR head: {worktree}\n"
        f"{format_status_entries(tracked)}\n"
        "Do not clean, reset, stash, switch, or discard these changes automatically. "
        "Inspect them and ask the user how to proceed."
    )


def list_registered_worktrees(repo_root: Path) -> list[dict[str, str]]:
    output = run(["git", "worktree", "list", "--porcelain", "-z"], cwd=repo_root).stdout
    worktrees = []
    current: dict[str, str] = {}
    for field in output.split("\0"):
        if not field:
            if current:
                worktrees.append(current)
                current = {}
            continue
        key, _, value = field.partition(" ")
        current[key] = value
    if current:
        worktrees.append(current)
    return worktrees


def existing_branch_worktree(repo_root: Path, branch: str) -> Path | None:
    full_ref = f"refs/heads/{branch}"
    for item in list_registered_worktrees(repo_root):
        if item.get("branch") == full_ref and item.get("worktree"):
            return Path(item["worktree"]).resolve()
    return None


def git_repo_root() -> Path:
    return Path(run(["git", "rev-parse", "--show-toplevel"]).stdout.strip()).resolve()


def remote_matches_owner_repo(url: str, owner: str, repo: str) -> bool:
    normalized = url.strip()
    patterns = (
        rf"^https://github\.com/{re.escape(owner)}/{re.escape(repo)}(?:\.git)?/?$",
        rf"^git@github\.com:{re.escape(owner)}/{re.escape(repo)}(?:\.git)?$",
        rf"^ssh://git@github\.com/{re.escape(owner)}/{re.escape(repo)}(?:\.git)?/?$",
    )
    return any(re.match(pattern, normalized) for pattern in patterns)


def matching_remote(repo_root: Path, owner: str, repo: str) -> str:
    remotes = run(["git", "remote"], cwd=repo_root).stdout.splitlines()
    for remote in remotes:
        urls = run(["git", "remote", "get-url", "--all", remote], cwd=repo_root, check=False)
        if urls.returncode != 0:
            continue
        if any(remote_matches_owner_repo(url, owner, repo) for url in urls.stdout.splitlines()):
            return remote
    raise ReportError(
        f"Current checkout is not configured for {owner}/{repo}. "
        f"Run this helper from the target repository checkout with an existing GitHub remote."
    )


def commit_exists(repo_root: Path, sha: str) -> bool:
    return run(["git", "cat-file", "-e", f"{sha}^{{commit}}"], cwd=repo_root, check=False).returncode == 0


def fetch_pr_refs(repo_root: Path, remote: str, number: int, base_ref: str) -> None:
    run(
        [
            "git",
            "fetch",
            remote,
            f"+refs/heads/{base_ref}:refs/remotes/{remote}/{base_ref}",
            f"+refs/pull/{number}/head:refs/remotes/{remote}/pr/{number}",
        ],
        cwd=repo_root,
    )


def ensure_pr_objects(repo_root: Path, remote: str, number: int, base_ref: str, base_sha: str, head_sha: str) -> None:
    if commit_exists(repo_root, base_sha) and commit_exists(repo_root, head_sha):
        return
    fetch_pr_refs(repo_root, remote, number, base_ref)
    missing = [sha for sha in (base_sha, head_sha) if not commit_exists(repo_root, sha)]
    if missing:
        raise ReportError(f"PR commit objects are still missing after targeted fetch: {', '.join(missing)}")


def prepare_linked_worktree(
    repo_root: Path,
    worktree: Path,
    head_sha: str,
    head_ref: str,
    task: str,
) -> dict[str, Any]:
    proc = run(
        [
            "python3",
            str(PREPARE_WORKTREE),
            "--worktree",
            str(worktree),
            "--commit",
            head_sha,
            "--task",
            task,
            "--mode",
            "branch",
            "--branch",
            head_ref,
        ],
        cwd=repo_root,
    )
    return json.loads(proc.stdout)


def ensure_pr_worktree(
    owner: str,
    repo: str,
    number: int,
    pr: dict[str, Any],
    state_dir: Path,
    explicit_root: str | None,
    repo_root: Path,
    remote: str,
    source_status: dict[str, Any],
) -> dict[str, Any]:
    worktree = Path(explicit_root).expanduser().resolve() if explicit_root else state_dir / "worktree"
    task = f"gh-prs/{owner}-{repo}-pr-{number}"
    base_sha = str(((pr.get("base") or {}).get("sha") or "")).strip()
    head_sha = str(((pr.get("head") or {}).get("sha") or "")).strip()
    head_ref = str(((pr.get("head") or {}).get("ref") or "")).strip()
    base_ref = str(((pr.get("base") or {}).get("ref") or "")).strip()
    if not base_sha or not head_sha:
        raise ReportError("PR base/head SHA is missing from GitHub payload")
    if not head_ref:
        raise ReportError("PR head ref is missing from GitHub payload")
    if not base_ref:
        raise ReportError("PR base ref is missing from GitHub payload")

    ensure_pr_objects(repo_root, remote, number, base_ref, base_sha, head_sha)
    existing = existing_branch_worktree(repo_root, head_ref) if explicit_root is None else None
    if existing is not None:
        worktree = existing
        prepared = {"branch": head_ref, "mode": "branch", "lock_paths": [], "lock_released": True}
        ownership = "reused"
        status = source_status if worktree == repo_root else worktree_status(worktree)
    else:
        prepared = prepare_linked_worktree(repo_root, worktree, head_sha, head_ref, task)
        ownership = "helper-created"
        status = worktree_status(worktree)

    validate_worktree_status(worktree, status)
    current_head = run(["git", "rev-parse", "HEAD"], cwd=worktree).stdout.strip()
    if current_head != head_sha:
        raise ReportError(
            f"Existing PR branch worktree is not at the GitHub PR head: {worktree}\n"
            f"Expected {head_sha}, got {current_head}.\n"
            "Do not switch or reset it automatically. Inspect the divergence and ask the user how to proceed."
        )

    return {
        "source_repo": str(repo_root),
        "remote": remote,
        "worktree": str(worktree),
        "branch": prepared.get("branch") or "",
        "checkout_mode": prepared.get("mode") or "detached",
        "ownership": ownership,
        "dirty_state": status,
        "task": task,
        "worktree_lock_paths": prepared.get("lock_paths") or [],
        "worktree_locks_released": prepared.get("lock_released"),
        "base_ref": base_ref,
        "base_sha": base_sha,
        "head_sha": head_sha,
    }


def normalize_diff(diff_text: str) -> str:
    lines = []
    for line in diff_text.splitlines():
        if line.startswith("index "):
            continue
        match = HUNK_HEADER_RE.match(line)
        if match:
            line = match.group(1)
        lines.append(line.rstrip())
    return "\n".join(lines).strip() + "\n"


def changed_files_from_diff(diff_text: str) -> list[str]:
    files: set[str] = set()
    for line in diff_text.splitlines():
        if not line.startswith("diff --git "):
            continue
        match = re.match(r"diff --git a/(.+?) b/(.+)$", line)
        if match:
            files.add(match.group(2))
    return sorted(files)


def verify_diff(worktree: Path, base_sha: str, head_sha: str, fetched_diff: str) -> dict[str, Any]:
    local_diff = run(["git", "diff", "--no-ext-diff", f"{base_sha}...{head_sha}"], cwd=worktree).stdout
    expected = normalize_diff(fetched_diff)
    actual = normalize_diff(local_diff)
    ok = actual == expected
    mismatch_preview: list[str] = []
    if not ok:
        mismatch_preview = list(
            difflib.unified_diff(
                expected.splitlines(),
                actual.splitlines(),
                fromfile="github-pr.diff",
                tofile="local-git.diff",
                lineterm="",
                n=2,
            )
        )[:80]
    return {
        "ok": ok,
        "local_diff": local_diff,
        "local_files": changed_files_from_diff(local_diff),
        "mismatch_preview": mismatch_preview,
    }


def line_excerpt_from_text(text: str, line: int | None, radius: int = 4) -> list[str]:
    if not line:
        return []
    lines = text.splitlines()
    start = max(1, line - radius)
    end = min(len(lines), line + radius)
    return [f"{number}: {lines[number - 1]}" for number in range(start, end + 1)]


def current_line_excerpt(worktree: Path, path: str | None, line: int | None, radius: int = 4) -> list[str]:
    if not path or not line:
        return []
    file_path = worktree / path
    if not file_path.is_file():
        return []
    return line_excerpt_from_text(file_path.read_text(encoding="utf-8", errors="replace"), line, radius)


def revision_line_excerpt(worktree: Path, rev: str, path: str | None, line: int | None, radius: int = 4) -> list[str]:
    if not rev or not path or not line:
        return []
    proc = run(["git", "show", f"{rev}:{path}"], cwd=worktree, check=False)
    if proc.returncode != 0:
        return []
    return line_excerpt_from_text(proc.stdout, line, radius)


def workflow_value(workflow_text: str, key: str) -> str | None:
    line_match = re.search(rf"^\s*{re.escape(key)}\s*:\s*(.+)$", workflow_text, flags=re.MULTILINE)
    if not line_match:
        return None
    value = line_match.group(1).strip()
    fallback_match = re.search(r"\|\|\s*['\"]([^'\"]+)['\"]", value)
    if fallback_match:
        return fallback_match.group(1).strip()
    quoted_match = re.match(r"['\"]([^'\"]+)['\"]\s*$", value)
    if quoted_match:
        return quoted_match.group(1).strip()
    if "${{" in value:
        return None
    if value:
        return value.split("#", 1)[0].strip()
    return None


def resolve_review_config(worktree: Path) -> dict[str, Any]:
    workflow_path = worktree / ".github" / "workflows" / "codex-review.yml"
    model = DEFAULT_CODEX_MODEL
    if workflow_path.is_file():
        workflow_text = workflow_path.read_text(encoding="utf-8")
        model = workflow_value(workflow_text, "codex_model") or model
    return {
        "workflow_path": str(workflow_path) if workflow_path.is_file() else "",
        "shared_policy_repository": SHARED_POLICY_REPOSITORY,
        "shared_policy_ref": SHARED_POLICY_REF,
        "model": model,
    }


def fetch_github_file(repository: str, ref: str, path: str) -> str:
    proc = run(["gh", "api", "--method", "GET", f"repos/{repository}/contents/{path}", "-f", f"ref={ref}"])
    payload = json.loads(proc.stdout)
    if payload.get("encoding") != "base64" or not payload.get("content"):
        raise ReportError(f"Unexpected GitHub contents payload for {repository}@{ref}:{path}")
    try:
        return base64.b64decode(str(payload["content"])).decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ReportError(f"Shared policy file is not UTF-8: {repository}@{ref}:{path}") from exc


def write_shared_policy_inputs(out_dir: Path, review_config: dict[str, Any]) -> dict[str, Path]:
    shared_dir = out_dir / "shared-policy"
    shared_dir.mkdir(parents=True, exist_ok=True)
    repository = str(review_config["shared_policy_repository"])
    ref = str(review_config["shared_policy_ref"])
    files = {
        "shared_agents_file": shared_dir / "AGENTS.md",
        "shared_pr_workflow_file": shared_dir / "docs" / "pr-workflow.md",
    }
    for key, relative_path in (
        ("shared_agents_file", "AGENTS.md"),
        ("shared_pr_workflow_file", "docs/pr-workflow.md"),
    ):
        files[key].parent.mkdir(parents=True, exist_ok=True)
        files[key].write_text(fetch_github_file(repository, ref, relative_path), encoding="utf-8")
    return files


def write_review_inputs(out_dir: Path, pr: dict[str, Any]) -> dict[str, Any]:
    pr_body_file = out_dir / "pr-body.md"
    milestone_file = out_dir / "milestone-description.md"
    pr_body_file.write_text(str(pr.get("body") or ""), encoding="utf-8")
    milestone = pr.get("milestone") if isinstance(pr.get("milestone"), dict) else None
    milestone_title = str((milestone or {}).get("title") or "")
    milestone_description = str((milestone or {}).get("description") or "")
    if milestone_title:
        milestone_file.write_text(milestone_description, encoding="utf-8")
    return {
        "pr_body_file": pr_body_file,
        "milestone_title": milestone_title,
        "milestone_description_file": milestone_file if milestone_title else None,
    }


def build_current_session_review_context(
    out_dir: Path,
    worktree: Path,
    base_sha: str,
    head_sha: str,
    pr: dict[str, Any],
    review_config: dict[str, Any],
) -> dict[str, Any]:
    inputs = write_review_inputs(out_dir, pr)
    shared_policy_inputs = write_shared_policy_inputs(out_dir, review_config)
    prompt_file = out_dir / "codex-pr-review-prompt.md"
    prompt_builder = SCRIPT_DIR / "build_local_codex_review_prompt.py"
    build_cmd = [
        "python3",
        str(prompt_builder),
        "--pr-body-file",
        str(inputs["pr_body_file"]),
        "--base",
        base_sha,
        "--head",
        head_sha,
        "--output",
        str(prompt_file),
        "--shared-agents-path",
        str(shared_policy_inputs["shared_agents_file"]),
        "--shared-pr-workflow-path",
        str(shared_policy_inputs["shared_pr_workflow_file"]),
        "--repo-agents-path",
        "AGENTS.md",
        "--repo-review-policy-path",
        "docs/codex-review-policy.md",
    ]
    if inputs["milestone_title"]:
        build_cmd.extend(["--milestone-title", inputs["milestone_title"]])
    if inputs["milestone_description_file"]:
        build_cmd.extend(["--milestone-description-file", str(inputs["milestone_description_file"])])
    run(build_cmd, cwd=worktree)

    return {
        "prompt_file": str(prompt_file),
        "pr_body_file": str(inputs["pr_body_file"]),
        "milestone_title": inputs["milestone_title"],
        "milestone_description_file": str(inputs["milestone_description_file"]) if inputs["milestone_description_file"] else "",
        "workflow_model": review_config["model"],
        "shared_policy_repository": review_config["shared_policy_repository"],
        "shared_policy_ref": review_config["shared_policy_ref"],
        "shared_agents_file": str(shared_policy_inputs["shared_agents_file"]),
        "shared_pr_workflow_file": str(shared_policy_inputs["shared_pr_workflow_file"]),
        "base_sha": base_sha,
        "head_sha": head_sha,
        "agent_action": "The current Codex session must read this prompt and inspect the exact worktree to identify additional review findings before asking for approval.",
    }


def is_codex_review_author(author: str) -> bool:
    normalized = author.strip().lower().replace("_", "-")
    return normalized in {"github-actions[bot]", "github-actions", "codex-review", "codex"}


def draft_thread_response(thread: dict[str, Any], change_label: str) -> str:
    body = thread.get("body_summary") or "Addressed the review finding."
    response = f"Fixed in <{change_label} commit>\n\nPlanned response: {body}"
    if is_codex_review_author(str(thread.get("author") or "")):
        return f"#codex-reply\n{response}"
    return response


def compact_text(text: str, limit: int = 1200) -> str:
    normalized = re.sub(r"\s+", " ", text).strip()
    if len(normalized) <= limit:
        return normalized
    return normalized[: limit - 3].rstrip() + "..."


def thread_comment_index(review_threads: list[Any]) -> dict[str, list[dict[str, Any]]]:
    indexed: dict[str, list[dict[str, Any]]] = {}
    for thread in review_threads:
        if not isinstance(thread, dict):
            continue
        thread_id = str(thread.get("id") or "")
        comments = []
        for node in ((thread.get("comments") or {}).get("nodes") or []):
            if not isinstance(node, dict):
                continue
            comments.append(
                {
                    "author": ((node.get("author") or {}).get("login") or ""),
                    "body_summary": compact_text(str(node.get("body") or "")),
                    "line": node.get("line") or node.get("originalLine"),
                    "path": node.get("path"),
                    "url": node.get("url"),
                }
            )
        if thread_id:
            indexed[thread_id] = comments
    return indexed


def trigger_only_body(body: str) -> bool:
    normalized = re.sub(r"\s+", " ", body).strip().lower()
    return not normalized or normalized in {"#codex-review", "/codex-review"}


def review_summary_covered_by_inline_threads(review: dict[str, Any], unresolved_threads: list[dict[str, Any]]) -> bool:
    review_id = str(review.get("id") or "")
    if not review_id:
        return False
    return any(str(thread.get("review_id") or "") == review_id for thread in unresolved_threads)


def draft_review_summary_response(review: dict[str, Any], change_label: str) -> str:
    url = review.get("html_url") or "the review-level change request"
    response = (
        f"Addressed {url} in <{change_label} commit>.\n\n"
        "Planned response: Agent must replace this with a concrete response covering every finding in the review."
    )
    if is_codex_review_author(str(review.get("author") or "")):
        return f"#codex-reply\n{response}"
    return response


def classify_review_summaries(
    summary: dict[str, Any],
    first_change_number: int,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    assessments: list[dict[str, Any]] = []
    top_level_responses: list[dict[str, Any]] = []
    non_actionable: list[dict[str, Any]] = []
    latest_change_requests = (summary.get("reviews") or {}).get("changes_requested") or []
    unresolved_threads = summary.get("unresolved_threads") or []
    inline_covered_ids = {
        str(item.get("id"))
        for item in latest_change_requests
        if item.get("id") is not None and review_summary_covered_by_inline_threads(item, unresolved_threads)
    }
    actionable_ids = {
        str(item.get("id"))
        for item in latest_change_requests
        if item.get("id") is not None and str(item.get("id")) not in inline_covered_ids
    }

    for offset, review in enumerate(latest_change_requests):
        if str(review.get("id") or "") in inline_covered_ids:
            continue
        change_label = f"Change {first_change_number + offset}"
        draft_response = draft_review_summary_response(review, change_label)
        assessment = {
            "review_id": review.get("id"),
            "review_url": review.get("html_url"),
            "review_author": review.get("author"),
            "state": review.get("state"),
            "commit_id": review.get("commit_id"),
            "review_body": review.get("body") or "",
            "current_code_assessment": "Agent must assess every finding in this latest change-request review against the exact PR worktree before asking for approval.",
            "proposed_fix_or_rationale": "Agent must provide a fix, already-fixed rationale, dispute rationale, or follow-up plan for every finding in this review.",
            "planned_commit": change_label,
            "response_route": "Top-level PR response linking the review URL because review summaries have no reply-thread endpoint.",
            "draft_top_level_response": draft_response,
        }
        assessments.append(assessment)
        top_level_responses.append(
            {
                "source_url": review.get("html_url"),
                "review_id": review.get("id"),
                "author": review.get("author"),
                "body": draft_response,
            }
        )

    for item in summary.get("review_summary_items") or []:
        body = str(item.get("body") or "")
        item_id = str(item.get("id")) if item.get("id") is not None else ""
        if item.get("source") == "reviews" and item_id in actionable_ids:
            continue
        if item.get("source") == "reviews" and item_id in inline_covered_ids:
            non_actionable.append(
                {
                    "source_url": item.get("html_url"),
                    "source": item.get("source"),
                    "reason": "covered by unresolved inline review threads from the same review",
                    "body_summary": compact_text(body, 240),
                }
            )
            continue
        if trigger_only_body(body):
            non_actionable.append(
                {
                    "source_url": item.get("html_url"),
                    "source": item.get("source"),
                    "reason": "empty or trigger-only body",
                }
            )
            continue
        reason = "review-summary context; latest review does not request changes"
        if item.get("source") == "reviews" and str(item.get("state") or "").upper() == "CHANGES_REQUESTED":
            reason = "superseded by a later review from the same author"
        non_actionable.append(
            {
                "source_url": item.get("html_url"),
                "source": item.get("source"),
                "reason": reason,
                "body_summary": compact_text(body, 240),
            }
        )
    return assessments, top_level_responses, non_actionable


def build_report(
    pr_url: str,
    owner: str,
    repo: str,
    number: int,
    context: dict[str, Any],
    worktree_state: dict[str, Any],
    diff_verification: dict[str, Any],
    review_config: dict[str, Any],
    current_session_review: dict[str, Any],
) -> dict[str, Any]:
    summary = context["summary"]
    pr = context["pr"]
    worktree = Path(worktree_state["worktree"])
    comments_by_thread = thread_comment_index(context.get("review_threads") or [])
    thread_assessments = []
    for index, thread in enumerate(summary.get("unresolved_threads") or [], start=1):
        change_label = f"Change {index}"
        path = thread.get("path")
        line = thread.get("line")
        original_line = thread.get("original_line")
        thread_assessments.append(
            {
                "comment_url": thread.get("url"),
                "file": path,
                "line": line,
                "original_line": original_line,
                "thread_id": thread.get("thread_id"),
                "comment_id": thread.get("comment_id"),
                "review_id": thread.get("review_id"),
                "review_comment_author": thread.get("author"),
                "review_comment": thread.get("body"),
                "thread_comments": comments_by_thread.get(str(thread.get("thread_id") or ""), []),
                "current_line_excerpt": current_line_excerpt(worktree, path, line),
                "base_line_excerpt": revision_line_excerpt(worktree, worktree_state["base_sha"], path, original_line or line),
                "current_code_assessment": "Agent must inspect the exact PR worktree and replace this with a concrete assessment before asking for approval.",
                "proposed_fix_or_rationale": "Agent must replace this with a concrete fix, already-fixed rationale, dispute rationale, or follow-up plan before asking for approval.",
                "planned_commit": change_label,
                "draft_in_thread_response": draft_thread_response(thread, change_label),
                "body_summary": thread.get("body_summary"),
            }
        )

    review_summary_assessments, top_level_responses, non_actionable_top_level_targets = classify_review_summaries(
        summary,
        len(thread_assessments) + 1,
    )

    proposed_commits = []

    write_categories = []
    if proposed_commits:
        write_categories.extend(["repo file edits", "git commits", "git push to PR head branch"])
    if thread_assessments:
        write_categories.append("inline review-thread replies")
    if top_level_responses:
        write_categories.append("top-level PR responses for latest review-level change requests")
    if summary.get("checks", {}).get("counts", {}).get("failed") or summary.get("checks", {}).get("counts", {}).get("cancelled"):
        write_categories.append("check rerun or new push after explicit approval")
    approval_request = "Approve all proposed items, approve selected items, or revise the proposal. No writes have been performed."
    if thread_assessments or review_summary_assessments:
        approval_request = "Approve responses to all unresolved inline and review-level change requests plus any proposed repo/check actions, approve selected items, or revise the proposal. No writes have been performed."

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "pr_url": pr_url,
        "repository": f"{owner}/{repo}",
        "number": number,
        "pr_title": pr.get("title"),
        "base_ref": worktree_state["base_ref"],
        "base_sha": worktree_state["base_sha"],
        "head_ref": str(((pr.get("head") or {}).get("ref") or "")).strip(),
        "head_sha": worktree_state["head_sha"],
        "worktree": worktree_state,
        "diff_verification": diff_verification,
        "canonical_diff_path": str(context["dir"].parent / "pr.diff"),
        "review_config": review_config,
        "current_session_review": current_session_review,
        "thread_assessments": thread_assessments,
        "review_summary_assessments": review_summary_assessments,
        "new_current_session_review_findings": [],
        "proposed_commits": proposed_commits,
        "draft_top_level_responses": top_level_responses,
        "non_actionable_top_level_targets": non_actionable_top_level_targets,
        "review_decision": summary.get("pr", {}).get("review_decision"),
        "required_check_state": summary.get("checks"),
        "write_categories_after_approval": sorted(set(write_categories)),
        "approval_request": approval_request,
        "mandatory_final_response_shape": [
            "PR review is ready for approval. No writes have been performed.",
            "PR state",
            "Unresolved thread assessments",
            "Unresolved review-level change request assessments",
            "New current-session review findings",
            "Proposed commits",
            "Draft top-level responses",
            "Write categories after approval",
            "Approval request",
        ],
        "raw_artifacts": context["manifest"].get("artifacts", {}),
    }


def build_approval_packet(report: dict[str, Any]) -> dict[str, Any]:
    checks = report.get("required_check_state") or {}
    check_counts = checks.get("counts") or {}
    artifact_dir = Path(report.get("canonical_diff_path") or ".").parent
    head_ref = report.get("head_ref") or ""
    push_remote = (report.get("worktree") or {}).get("remote") or ""
    push_args = ["git", "push", push_remote, f"HEAD:{head_ref}"] if push_remote and head_ref else []
    return {
        "packet_version": 1,
        "generation_id": report["generation_id"],
        "generated_at": report["generated_at"],
        "pr_state": {
            "repository": report["repository"],
            "number": report["number"],
            "title": report.get("pr_title"),
            "url": report["pr_url"],
            "base_ref": report.get("base_ref"),
            "base_sha": report["base_sha"],
            "head_ref": report.get("head_ref"),
            "head_sha": report["head_sha"],
            "review_decision": report.get("review_decision"),
            "required_check_counts": check_counts,
            "required_check_groups": checks.get("groups") or {},
        },
        "worktree": report["worktree"],
        "post_approval": {
            "artifact_dir": str(artifact_dir),
            "reply_body_dir": str(artifact_dir / "replies"),
            "push_remote": push_remote,
            "head_ref": head_ref,
            "push_refspec": f"HEAD:{head_ref}" if head_ref else "",
            "push_args": push_args,
            "push_command": shlex.join(push_args) if push_args else "",
        },
        "changed_files": report["diff_verification"].get("local_files") or [],
        "canonical_diff_path": report.get("canonical_diff_path"),
        "diff_verified": report["diff_verification"].get("ok"),
        "current_session_review": report["current_session_review"],
        "unresolved_thread_assessments": [
            {
                "comment_url": item.get("comment_url"),
                "file": item.get("file"),
                "line": item.get("line"),
                "original_line": item.get("original_line"),
                "thread_id": item.get("thread_id"),
                "comment_id": item.get("comment_id"),
                "review_id": item.get("review_id"),
                "review_comment_author": item.get("review_comment_author"),
                "review_comment": item.get("review_comment"),
                "thread_comments": item.get("thread_comments") or [],
                "current_line_excerpt": item.get("current_line_excerpt") or [],
                "base_line_excerpt": item.get("base_line_excerpt") or [],
                "current_code_assessment": item.get("current_code_assessment"),
                "proposed_fix_or_rationale": item.get("proposed_fix_or_rationale"),
                "planned_commit": item.get("planned_commit"),
                "draft_in_thread_response": item.get("draft_in_thread_response"),
            }
            for item in report.get("thread_assessments") or []
        ],
        "unresolved_review_summary_assessments": report.get("review_summary_assessments") or [],
        "new_current_session_review_findings": report.get("new_current_session_review_findings") or [],
        "proposed_commits": report.get("proposed_commits") or [],
        "draft_top_level_responses": report.get("draft_top_level_responses") or [],
        "non_actionable_top_level_targets": report.get("non_actionable_top_level_targets") or [],
        "write_categories_after_approval": report.get("write_categories_after_approval") or [],
        "approval_request": report.get("approval_request"),
        "debug_artifacts": {
            "review_report": "review_report.json",
            "review_report_md": "review_report.md",
            "raw_artifacts": report.get("raw_artifacts") or {},
        },
    }


def write_approval_packet_md(path: Path, packet: dict[str, Any]) -> None:
    pr = packet["pr_state"]
    checks = pr.get("required_check_counts") or {}
    lines = [
        f"# PR Approval Packet: {pr['repository']} #{pr['number']}",
        "",
        f"- PR: {pr['url']}",
        f"- Generation: `{packet.get('generation_id')}`",
        f"- Title: {pr.get('title') or '(unknown)'}",
        f"- Base: `{pr.get('base_ref')}` `{pr.get('base_sha')}`",
        f"- Head: `{pr.get('head_ref')}` `{pr.get('head_sha')}`",
        f"- Review decision: `{pr.get('review_decision')}`",
        f"- Checks: success={checks.get('success', 0)} failed={checks.get('failed', 0)} pending={checks.get('pending', 0)} cancelled={checks.get('cancelled', 0)} other={checks.get('other', 0)}",
        f"- Diff verified: `{packet.get('diff_verified')}`",
        f"- Canonical diff: `{packet.get('canonical_diff_path')}`",
        f"- Changed files: {', '.join(packet.get('changed_files') or []) or 'none'}",
        f"- Worktree: `{packet['worktree']['worktree']}`",
        f"- Worktree ownership: `{packet['worktree'].get('ownership') or '(unknown)'}`",
        f"- Worktree state: `{(packet['worktree'].get('dirty_state') or {}).get('classification') or 'unknown'}`",
        f"- Artifact dir: `{packet.get('post_approval', {}).get('artifact_dir')}`",
        f"- Reply body dir: `{packet.get('post_approval', {}).get('reply_body_dir')}`",
        f"- Push command: `{packet.get('post_approval', {}).get('push_command')}`",
        f"- Current-session prompt: `{packet['current_session_review']['prompt_file']}`",
        f"- Inline replies required after approval: `{'yes' if packet.get('unresolved_thread_assessments') else 'no'}`",
        "",
        "## Unresolved Threads",
        "",
    ]
    threads = packet.get("unresolved_thread_assessments") or []
    if threads:
        for item in threads:
            lines.extend(
                [
                    f"### {item.get('file') or '(no file)'}:{item.get('line') or '?'}",
                    f"- Comment URL: {item.get('comment_url') or '(unknown)'}",
                    f"- Review comment author: `{item.get('review_comment_author') or '(unknown)'}`",
                    f"- Planned commit: `{item.get('planned_commit')}`",
                    f"- Current assessment: {item.get('current_code_assessment')}",
                    f"- Proposed fix/rationale: {item.get('proposed_fix_or_rationale')}",
                    f"- Draft inline response: {item.get('draft_in_thread_response')}",
                    "- Current excerpt:",
                    "```text",
                    "\n".join(item.get("current_line_excerpt") or []),
                    "```",
                    "- Base excerpt:",
                    "```text",
                    "\n".join(item.get("base_line_excerpt") or []),
                    "```",
                    "",
                ]
            )
    else:
        lines.extend(["- None", ""])
    lines.extend(["## Unresolved Review-Level Change Requests", ""])
    review_summaries = packet.get("unresolved_review_summary_assessments") or []
    if review_summaries:
        for item in review_summaries:
            lines.extend(
                [
                    f"### Review {item.get('review_id') or '(unknown)'}",
                    f"- URL: {item.get('review_url') or '(unknown)'}",
                    f"- Author: `{item.get('review_author') or '(unknown)'}`",
                    f"- State: `{item.get('state') or '(unknown)'}`",
                    f"- Commit: `{item.get('commit_id') or '(unknown)'}`",
                    f"- Planned commit: `{item.get('planned_commit')}`",
                    f"- Current assessment: {item.get('current_code_assessment')}",
                    f"- Proposed fix/rationale: {item.get('proposed_fix_or_rationale')}",
                    f"- Response route: {item.get('response_route')}",
                    "- Review body:",
                    "```text",
                    item.get("review_body") or "",
                    "```",
                    "- Draft top-level response:",
                    "```text",
                    item.get("draft_top_level_response") or "",
                    "```",
                    "",
                ]
            )
    else:
        lines.extend(["- None", ""])
    lines.extend(["## Proposed Commits", ""])
    if packet.get("proposed_commits"):
        for commit in packet["proposed_commits"]:
            lines.append(f"- `{commit.get('label')}`: {commit.get('purpose')}")
    else:
        lines.append("- None")
    lines.extend(["", "## Actionable Top-Level Responses", ""])
    if packet.get("draft_top_level_responses"):
        for response in packet["draft_top_level_responses"]:
            lines.append(f"- {response.get('source_url') or '(unknown)'}: {response.get('body') or ''}")
    else:
        lines.append("- None")
    lines.extend(["", "## Non-Actionable Top-Level Targets", ""])
    if packet.get("non_actionable_top_level_targets"):
        for target in packet["non_actionable_top_level_targets"]:
            lines.append(f"- {target.get('source_url') or '(unknown)'}: {target.get('reason')}")
    else:
        lines.append("- None")
    lines.extend(["", "## Write Categories After Approval", ""])
    if packet.get("write_categories_after_approval"):
        for category in packet["write_categories_after_approval"]:
            lines.append(f"- {category}")
    else:
        lines.append("- None")
    lines.extend(["", "## Approval Request", "", packet.get("approval_request") or "", ""])
    path.write_text("\n".join(lines), encoding="utf-8")


def write_markdown_report(path: Path, report: dict[str, Any]) -> None:
    lines = [
        f"# PR Approval Review Report: {report['repository']} #{report['number']}",
        "",
        f"- PR: {report['pr_url']}",
        f"- Generation: `{report.get('generation_id')}`",
        f"- Title: {report.get('pr_title') or '(unknown)'}",
        f"- Worktree: `{report['worktree']['worktree']}`",
        f"- Checkout mode: `{report['worktree'].get('checkout_mode') or 'detached'}`",
        f"- Worktree ownership: `{report['worktree'].get('ownership') or '(unknown)'}`",
        f"- Worktree state: `{(report['worktree'].get('dirty_state') or {}).get('classification') or 'unknown'}`",
        f"- Branch: `{report['worktree'].get('branch') or '(detached)'}`",
        f"- Base: `{report.get('base_ref')}` `{report['worktree']['base_sha']}`",
        f"- Head: `{report.get('head_ref')}` `{report['worktree']['head_sha']}`",
        f"- Diff verified: `{report['diff_verification']['ok']}`",
        f"- Canonical diff: `{report.get('canonical_diff_path')}`",
        f"- Changed files: {', '.join(report['diff_verification'].get('local_files') or []) or 'none'}",
        f"- Review decision: `{report.get('review_decision')}`",
        "",
        "## Unresolved Inline Thread Assessments",
        "",
    ]
    if report["thread_assessments"]:
        for item in report["thread_assessments"]:
            location = f"{item.get('file') or '(no file)'}:{item.get('line') or '?'}"
            lines.extend(
                [
                    f"### {location}",
                    f"- URL: {item.get('comment_url') or '(unknown)'}",
                    f"- Review comment author: `{item.get('review_comment_author') or '(unknown)'}`",
                    f"- Planned commit: `{item['planned_commit']}`",
                    f"- Current-code assessment: {item['current_code_assessment']}",
                    f"- Proposed fix/rationale: {item['proposed_fix_or_rationale']}",
                    "- Review comment:",
                    "```text",
                    item.get("review_comment") or "",
                    "```",
                    "- Thread comments:",
                    "```text",
                    "\n\n".join(
                        f"{comment.get('url')}\n{comment.get('body_summary')}"
                        for comment in item.get("thread_comments") or []
                    ),
                    "```",
                    "- Current line excerpt:",
                    "```text",
                    "\n".join(item.get("current_line_excerpt") or []),
                    "```",
                    "- Base line excerpt:",
                    "```text",
                    "\n".join(item.get("base_line_excerpt") or []),
                    "```",
                    "- Draft in-thread response:",
                    "```text",
                    item["draft_in_thread_response"],
                    "```",
                    "",
                ]
            )
    else:
        lines.extend(["- None", ""])

    lines.extend(["## Unresolved Review-Level Change Requests", ""])
    if report["review_summary_assessments"]:
        for item in report["review_summary_assessments"]:
            lines.extend(
                [
                    f"### Review {item.get('review_id') or '(unknown)'}",
                    f"- URL: {item.get('review_url') or '(unknown)'}",
                    f"- Author: `{item.get('review_author') or '(unknown)'}`",
                    f"- State: `{item.get('state') or '(unknown)'}`",
                    f"- Commit: `{item.get('commit_id') or '(unknown)'}`",
                    "- Review body:",
                    "```text",
                    item.get("review_body") or "",
                    "```",
                    f"- Current assessment: {item.get('current_code_assessment')}",
                    f"- Proposed fix/rationale: {item.get('proposed_fix_or_rationale')}",
                    f"- Planned commit: `{item.get('planned_commit')}`",
                    f"- Response route: {item.get('response_route')}",
                    "- Draft top-level response:",
                    "```text",
                    item.get("draft_top_level_response") or "",
                    "```",
                    "",
                ]
            )
    else:
        lines.extend(["- None", ""])

    lines.extend(["## Current-Session Review Context", ""])
    current_session_review = report["current_session_review"]
    lines.extend(
        [
            f"- Workflow-equivalent prompt: `{current_session_review['prompt_file']}`",
            f"- PR body file: `{current_session_review['pr_body_file']}`",
            f"- Base/head: `{current_session_review['base_sha']}` / `{current_session_review['head_sha']}`",
            f"- Workflow model setting: `{current_session_review['workflow_model']}`",
            f"- Agent action: {current_session_review['agent_action']}",
            "",
        ]
    )
    if current_session_review.get("milestone_title"):
        lines.extend(
            [
                f"- Milestone: `{current_session_review['milestone_title']}`",
                f"- Milestone description file: `{current_session_review['milestone_description_file']}`",
                "",
            ]
        )

    lines.extend(["## Proposed Commits", ""])
    if report["proposed_commits"]:
        for commit in report["proposed_commits"]:
            lines.append(f"- `{commit['label']}`: {commit['purpose']}")
    else:
        lines.append("- None")
    lines.extend(["", "## Draft Top-Level Responses", ""])
    if report["draft_top_level_responses"]:
        for response in report["draft_top_level_responses"]:
            lines.append(f"- {response.get('source_url') or '(unknown)'}: {response['body']}")
    else:
        lines.append("- None")
    lines.extend(["", "## Non-Actionable Top-Level Targets", ""])
    if report.get("non_actionable_top_level_targets"):
        for target in report["non_actionable_top_level_targets"]:
            lines.append(f"- {target.get('source_url') or '(unknown)'}: {target.get('reason')}")
    else:
        lines.append("- None")
    lines.extend(["", "## Required Checks", ""])
    checks = report["required_check_state"] or {}
    for bucket, count in (checks.get("counts") or {}).items():
        lines.append(f"- {bucket}: `{count}`")
    lines.extend(["", "## Write Categories After Approval", ""])
    if report["write_categories_after_approval"]:
        for category in report["write_categories_after_approval"]:
            lines.append(f"- {category}")
    else:
        lines.append("- None")
    lines.extend(["", "## Approval Request", "", report["approval_request"], ""])
    lines.extend(
        [
            "## Mandatory Final Response Shape",
            "",
            "Use this shape for the user-facing approval prompt. Replace helper placeholders with concrete assessments and draft responses. Keep future commit hashes as placeholders such as `<Change 1 commit>`.",
            "",
            "```text",
            "PR review is ready for approval. No writes have been performed.",
            "",
            "PR state:",
            "- Repository:",
            "- PR:",
            "- Base/head:",
            "- Review decision:",
            "- Required checks:",
            "",
            "Unresolved inline thread assessments:",
            "1. <file:line>",
            "   - Comment URL:",
            "   - Current-code assessment:",
            "   - Proposed fix or rationale:",
            "   - Planned commit:",
            "   - Draft inline response:",
            "",
            "New current-session review findings:",
            "1. <finding or None>",
            "",
            "Proposed commits:",
            "1. <Change N>",
            "   - Files:",
            "   - Findings:",
            "   - Validation:",
            "",
            "Draft top-level responses:",
            "1. None unless the user explicitly requested non-inline PR comments.",
            "",
            "Write categories after approval:",
            "- <exact category>",
            "",
            "Approval request:",
            "Approve all items, approve selected items, or revise the proposal.",
            "```",
            "",
        ]
    )
    path.write_text("\n".join(lines), encoding="utf-8")


def main() -> int:
    args = parse_args()
    lock_fd: int | None = None
    lock_path: Path | None = None
    try:
        owner, repo, number = parse_pr_url(args.pr_url)
        repo_root = git_repo_root()
        out_dir = Path(args.out_dir).expanduser().resolve() if args.out_dir else default_out_dir(owner, repo, number)
        source_status = worktree_status(repo_root, out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        lock_path = out_dir / "session.lock"
        lock_fd = acquire_lock(lock_path)
        generation_id = str(uuid.uuid4())
        run_state_path = out_dir / "run_state.json"
        write_json_atomic(
            run_state_path,
            {
                "generation_id": generation_id,
                "status": "in-progress",
                "started_at": datetime.now(timezone.utc).isoformat(),
                "pr_url": args.pr_url,
            },
        )
        remote = matching_remote(repo_root, owner, repo)

        run_dir = out_dir / "runs" / generation_id
        run_dir.mkdir(parents=True)
        context = fetch_context(args.pr_url, run_dir)
        write_json(run_dir / "context" / "generation.json", {"generation_id": generation_id})
        worktree_state = ensure_pr_worktree(
            owner,
            repo,
            number,
            context["pr"],
            out_dir,
            args.worktree_root,
            repo_root,
            remote,
            source_status,
        )
        worktree = Path(worktree_state["worktree"])
        diff_verification = verify_diff(
            worktree,
            worktree_state["base_sha"],
            worktree_state["head_sha"],
            context["diff"],
        )
        if not diff_verification["ok"]:
            raise ReportError("Local diff does not match fetched PR diff")
        canonical_diff_path = run_dir / "pr.diff"
        canonical_diff_path.write_text(diff_verification.get("local_diff") or "", encoding="utf-8")
        diff_verification.pop("local_diff", None)

        review_config = resolve_review_config(worktree)
        current_session_review = build_current_session_review_context(
            run_dir,
            worktree,
            worktree_state["base_sha"],
            worktree_state["head_sha"],
            context["pr"],
            review_config,
        )
        final_status = worktree_status(worktree, out_dir if worktree == repo_root else None)
        validate_worktree_status(worktree, final_status)
        worktree_state["dirty_state"] = final_status

        report = build_report(
            args.pr_url,
            owner,
            repo,
            number,
            context,
            worktree_state,
            diff_verification,
            review_config,
            current_session_review,
        )
        report["generation_id"] = generation_id
        report["current_session_review"]["generation_id"] = generation_id
        write_json(run_dir / "review_report.json", report)
        write_markdown_report(run_dir / "review_report.md", report)
        approval_packet = build_approval_packet(report)
        Path(approval_packet["post_approval"]["reply_body_dir"]).mkdir(parents=True, exist_ok=True)
        write_json(run_dir / "approval_packet.json", approval_packet)
        write_approval_packet_md(run_dir / "approval_packet.md", approval_packet)
        worktree_state_path = run_dir / "worktree_state.json"
        write_json(
            worktree_state_path,
            {
                **worktree_state,
                "generation_id": generation_id,
                "pr_url": args.pr_url,
                "lifecycle_state": "pre-approval-review",
                "lock_path": str(lock_path),
                "lock_released": True,
            },
        )
        published = {
            "approval_packet.json": run_dir / "approval_packet.json",
            "approval_packet.md": run_dir / "approval_packet.md",
            "review_report.json": run_dir / "review_report.json",
            "review_report.md": run_dir / "review_report.md",
            "worktree_state.json": worktree_state_path,
        }
        for name, source in published.items():
            publish_file(source, out_dir / name)
        write_json_atomic(
            run_state_path,
            {
                "generation_id": generation_id,
                "status": "complete",
                "completed_at": datetime.now(timezone.utc).isoformat(),
                "pr_url": args.pr_url,
                "head_sha": worktree_state["head_sha"],
                "run_dir": str(run_dir),
            },
        )
        print(
            json.dumps(
                {
                    "approval_packet": str(out_dir / "approval_packet.json"),
                    "approval_packet_md": str(out_dir / "approval_packet.md"),
                    "review_report": str(out_dir / "review_report.json"),
                    "review_report_md": str(out_dir / "review_report.md"),
                    "worktree_state": str(out_dir / "worktree_state.json"),
                    "worktree": worktree_state["worktree"],
                    "branch": worktree_state.get("branch") or "",
                    "checkout_mode": worktree_state.get("checkout_mode") or "detached",
                    "canonical_diff": str(canonical_diff_path),
                    "current_session_review_prompt": current_session_review["prompt_file"],
                },
                indent=2,
                sort_keys=True,
            )
        )
        return 0
    except AuthError as exc:
        print(f"error: {exc}", file=sys.stderr)
        print(
            "auth failure: exit this session, source the correct project fine-grained token, and resume.",
            file=sys.stderr,
        )
        return 1
    except RetryableEnvironmentError as exc:
        print(f"error: {exc}", file=sys.stderr)
        print(
            "retryable environment failure: retry the exact same review_pr_for_approval.py command once with escalated execution.",
            file=sys.stderr,
        )
        return 1
    except ReportError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        if lock_path is not None:
            release_lock(lock_path, lock_fd)


if __name__ == "__main__":
    sys.exit(main())
