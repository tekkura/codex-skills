#!/usr/bin/env python3
"""Build a read-only, decision-ready PR review report for approval.

This is the canonical existing-PR review entrypoint for the gh-prs skill. It
fetches GitHub state, prepares an isolated local checkout at the exact PR head,
runs the local Codex review gate, and writes concise report artifacts for the
agent to use before asking the user for approval.
"""

from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


PR_URL_RE = re.compile(
    r"^https?://github\.com/(?P<owner>[^/]+)/(?P<repo>[^/]+)/pull/(?P<number>\d+)(?:/.*)?$"
)
DEFAULT_CODEX_MODEL = "gpt-5.5"
SCRIPT_DIR = Path(__file__).resolve().parent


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
    parser.add_argument(
        "--codex-bin",
        default="codex",
        help="Codex executable to run for the local review gate.",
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
                "api.openai.com",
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


def remote_url(owner: str, repo: str) -> str:
    return f"https://github.com/{owner}/{repo}.git"


def ensure_repo_cache(owner: str, repo: str, repo_dir: Path) -> None:
    if (repo_dir / ".git").is_dir():
        run(["git", "remote", "set-url", "origin", remote_url(owner, repo)], cwd=repo_dir)
        return
    repo_dir.parent.mkdir(parents=True, exist_ok=True)
    run(["git", "clone", "--no-checkout", remote_url(owner, repo), str(repo_dir)])


def ensure_clean_worktree(worktree: Path) -> None:
    if not worktree.exists():
        return
    status = run(["git", "status", "--porcelain"], cwd=worktree).stdout.strip()
    if status:
        raise ReportError(f"PR worktree has uncommitted changes: {worktree}")


def fetch_pr_refs(repo_dir: Path, number: int, base_ref: str) -> None:
    run(
        [
            "git",
            "fetch",
            "origin",
            f"+refs/heads/{base_ref}:refs/remotes/origin/{base_ref}",
            f"+refs/pull/{number}/head:refs/remotes/origin/pr/{number}",
        ],
        cwd=repo_dir,
    )


def ensure_pr_worktree(
    owner: str,
    repo: str,
    number: int,
    pr: dict[str, Any],
    state_dir: Path,
    explicit_root: str | None,
) -> dict[str, Any]:
    repo_dir = state_dir / "repo"
    worktree = Path(explicit_root).expanduser().resolve() if explicit_root else state_dir / "worktree"
    branch = f"codex-pr-review/{owner}-{repo}-pr-{number}"
    base_sha = str(((pr.get("base") or {}).get("sha") or "")).strip()
    head_sha = str(((pr.get("head") or {}).get("sha") or "")).strip()
    base_ref = str(((pr.get("base") or {}).get("ref") or "")).strip()
    if not base_sha or not head_sha:
        raise ReportError("PR base/head SHA is missing from GitHub payload")
    if not base_ref:
        raise ReportError("PR base ref is missing from GitHub payload")

    ensure_repo_cache(owner, repo, repo_dir)
    fetch_pr_refs(repo_dir, number, base_ref)

    if worktree.exists():
        ensure_clean_worktree(worktree)
    else:
        worktree.parent.mkdir(parents=True, exist_ok=True)
        run(["git", "worktree", "add", "-B", branch, str(worktree), head_sha], cwd=repo_dir)

    ensure_clean_worktree(worktree)
    fetch_pr_refs(repo_dir, number, base_ref)
    run(["git", "switch", "-C", branch, head_sha], cwd=worktree)
    current_head = run(["git", "rev-parse", "HEAD"], cwd=worktree).stdout.strip()
    if current_head != head_sha:
        raise ReportError(f"Worktree HEAD mismatch: expected {head_sha}, got {current_head}")

    return {
        "repo_dir": str(repo_dir),
        "worktree": str(worktree),
        "branch": branch,
        "base_ref": base_ref,
        "base_sha": base_sha,
        "head_sha": head_sha,
    }


def normalize_diff(diff_text: str) -> str:
    lines = []
    for line in diff_text.splitlines():
        if line.startswith("index "):
            continue
        lines.append(line.rstrip())
    return "\n".join(lines).strip() + "\n"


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
        "local_files": sorted(run(["git", "diff", "--name-only", f"{base_sha}...{head_sha}"], cwd=worktree).stdout.splitlines()),
        "mismatch_preview": mismatch_preview,
    }


def current_line_excerpt(worktree: Path, path: str | None, line: int | None, radius: int = 4) -> list[str]:
    if not path or not line:
        return []
    file_path = worktree / path
    if not file_path.is_file():
        return []
    lines = file_path.read_text(encoding="utf-8", errors="replace").splitlines()
    start = max(1, line - radius)
    end = min(len(lines), line + radius)
    return [f"{number}: {lines[number - 1]}" for number in range(start, end + 1)]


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
    prompt_path = ".github/codex/prompts/review.md"
    model = DEFAULT_CODEX_MODEL
    if workflow_path.is_file():
        workflow_text = workflow_path.read_text(encoding="utf-8")
        prompt_path = workflow_value(workflow_text, "review_prompt_path") or prompt_path
        model = workflow_value(workflow_text, "codex_model") or model
    return {
        "workflow_path": str(workflow_path) if workflow_path.is_file() else "",
        "review_prompt_path": prompt_path,
        "review_prompt_exists": (worktree / prompt_path).is_file(),
        "model": model,
    }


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


def parse_codex_findings(output: str) -> dict[str, Any]:
    try:
        payload = json.loads(output)
    except json.JSONDecodeError:
        raw_summary = output.strip()[:4000]
        comments = []
        if "Review comment:" in output or re.search(r"^\s*-\s*\[P[0-3]\]", output, flags=re.MULTILINE):
            comments.append(
                {
                    "source": "local_codex_review_text",
                    "body": raw_summary,
                }
            )
        return {
            "strict_json": False,
            "comments": comments,
            "raw_summary": raw_summary,
        }
    comments = payload.get("comments") if isinstance(payload, dict) else None
    if not isinstance(comments, list):
        comments = []
    return {
        "strict_json": True,
        "comments": comments,
        "raw_summary": "",
    }


def remove_python_caches(worktree: Path) -> None:
    for cache_dir in worktree.rglob("__pycache__"):
        if ".git" in cache_dir.parts:
            continue
        for child in cache_dir.iterdir():
            child.unlink()
        cache_dir.rmdir()


def run_local_review(
    args: argparse.Namespace,
    out_dir: Path,
    worktree: Path,
    base_sha: str,
    head_sha: str,
    pr: dict[str, Any],
    review_config: dict[str, Any],
) -> dict[str, Any]:
    inputs = write_review_inputs(out_dir, pr)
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
        "--review-prompt-path",
        review_config["review_prompt_path"],
    ]
    if inputs["milestone_title"]:
        build_cmd.extend(["--milestone-title", inputs["milestone_title"]])
    if inputs["milestone_description_file"]:
        build_cmd.extend(["--milestone-description-file", str(inputs["milestone_description_file"])])
    run(build_cmd, cwd=worktree)

    supports_prompt_with_base = review_config.get("supports_prompt_with_base", False)
    review_cmd = [args.codex_bin, "-m", review_config["model"], "review", "--base", base_sha]
    input_text = None
    if supports_prompt_with_base:
        input_text = prompt_file.read_text(encoding="utf-8")
        review_cmd.append("-")
    proc = run(review_cmd, cwd=worktree, input_text=input_text, check=False)
    combined = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
    parsed = parse_codex_findings(proc.stdout.strip())
    return {
        "command": review_cmd,
        "returncode": proc.returncode,
        "prompt_file": str(prompt_file),
        "prompt_passed_to_cli": supports_prompt_with_base,
        "prompt_limitation": (
            ""
            if supports_prompt_with_base
            else "This Codex CLI rejects a custom review prompt with --base; prompt was built for audit but not passed to codex review."
        ),
        "strict_json": parsed["strict_json"],
        "comments": parsed["comments"],
        "raw_summary": parsed["raw_summary"],
        "stdout": proc.stdout.strip(),
        "stderr": proc.stderr.strip(),
        "output_file": str(out_dir / "local_codex_review_output.txt"),
        "requires_escalated_retry": proc.returncode != 0 and any(
            token in combined.lower()
            for token in ("permission", "sandbox", "network", "dns", "api.openai.com", "connection")
        ),
    }


def classify_thread(thread: dict[str, Any]) -> str:
    verdict = thread.get("codex_verdict")
    action = thread.get("suggested_action")
    if verdict == "AGREE":
        return "agree-ready-to-resolve"
    if action == "awaiting_verdict":
        return "awaiting-verdict"
    if action == "needs_followup_fix":
        return "needs-follow-up"
    if action == "needs_codex_reply":
        return "valid-unfixed"
    return "needs-follow-up"


def draft_thread_response(thread: dict[str, Any], change_label: str) -> str:
    body = thread.get("body_summary") or "Addressed the review finding."
    return f"#codex-reply\nFixed in <{change_label} commit>\n\nPlanned response: {body}"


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


def build_report(
    pr_url: str,
    owner: str,
    repo: str,
    number: int,
    context: dict[str, Any],
    worktree_state: dict[str, Any],
    diff_verification: dict[str, Any],
    review_config: dict[str, Any],
    local_review: dict[str, Any],
) -> dict[str, Any]:
    summary = context["summary"]
    pr = context["pr"]
    worktree = Path(worktree_state["worktree"])
    comments_by_thread = thread_comment_index(context.get("review_threads") or [])
    thread_assessments = []
    for index, thread in enumerate(summary.get("unresolved_threads") or [], start=1):
        classification = classify_thread(thread)
        change_label = f"Change {index}"
        path = thread.get("path")
        line = thread.get("line")
        thread_assessments.append(
            {
                "classification": classification,
                "comment_url": thread.get("url"),
                "file": path,
                "line": line,
                "thread_id": thread.get("thread_id"),
                "comment_id": thread.get("comment_id"),
                "review_comment": thread.get("body"),
                "thread_comments": comments_by_thread.get(str(thread.get("thread_id") or ""), []),
                "current_line_excerpt": current_line_excerpt(worktree, path, line),
                "current_code_assessment": "Agent must inspect the exact PR worktree and replace this with a concrete assessment before asking for approval.",
                "proposed_fix_or_rationale": "Agent must replace this with a concrete fix, already-fixed rationale, dispute rationale, or follow-up plan before asking for approval.",
                "planned_commit": change_label,
                "draft_in_thread_response": draft_thread_response(thread, change_label),
                "body_summary": thread.get("body_summary"),
            }
        )

    local_comments = local_review.get("comments") or []
    proposed_commits = []
    for item in thread_assessments:
        proposed_commits.append(
            {
                "label": item["planned_commit"],
                "purpose": f"Address unresolved PR review feedback for {item.get('file') or '(unknown file)'}:{item.get('line') or '?'}",
                "files": [item["file"]] if item.get("file") else [],
                "findings": [item["comment_url"]] if item.get("comment_url") else [],
                "validation": ["Re-run the canonical PR review helper after edits."],
            }
        )
    if local_comments:
        proposed_commits.append(
            {
                "label": f"Change {len(proposed_commits) + 1}",
                "purpose": "Address newly discovered local Codex review findings.",
                "files": sorted({str(item.get("path") or item.get("file") or "") for item in local_comments if isinstance(item, dict)}),
                "findings": local_comments,
                "validation": ["Re-run local Codex review until it returns no blocking comments."],
            }
        )

    write_categories = []
    if proposed_commits:
        write_categories.extend(["repo file edits", "git commits", "git push to approved branch"])
    if any(item["classification"] in ("valid-unfixed", "needs-follow-up") for item in thread_assessments):
        write_categories.append("inline review-thread #codex-reply comments")
    if summary.get("review_summary_items"):
        write_categories.append("top-level PR comments for review-summary findings")
    if summary.get("checks", {}).get("counts", {}).get("failed") or summary.get("checks", {}).get("counts", {}).get("cancelled"):
        write_categories.append("check rerun or new push after explicit approval")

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
        "review_config": review_config,
        "local_review": local_review,
        "thread_assessments": thread_assessments,
        "new_local_review_findings": local_comments,
        "proposed_commits": proposed_commits,
        "draft_top_level_responses": [
            {
                "source_url": item.get("html_url"),
                "body": f"Planned response after approval: addressed in <Change commit>. {str(item.get('body') or '')[:240]}",
            }
            for item in summary.get("review_summary_items") or []
        ],
        "review_decision": summary.get("pr", {}).get("review_decision"),
        "required_check_state": summary.get("checks"),
        "write_categories_after_approval": sorted(set(write_categories)),
        "approval_request": "Approve all proposed items, approve selected items, or revise the proposal. No writes have been performed.",
        "mandatory_final_response_shape": [
            "PR review is ready for approval. No writes have been performed.",
            "PR state",
            "Unresolved thread assessments",
            "New local-review findings",
            "Proposed commits",
            "Draft top-level responses",
            "Write categories after approval",
            "Approval request",
        ],
        "raw_artifacts": context["manifest"].get("artifacts", {}),
    }


def write_markdown_report(path: Path, report: dict[str, Any]) -> None:
    lines = [
        f"# PR Approval Review Report: {report['repository']} #{report['number']}",
        "",
        f"- PR: {report['pr_url']}",
        f"- Title: {report.get('pr_title') or '(unknown)'}",
        f"- Worktree: `{report['worktree']['worktree']}`",
        f"- Branch: `{report['worktree']['branch']}`",
        f"- Base: `{report.get('base_ref')}` `{report['worktree']['base_sha']}`",
        f"- Head: `{report.get('head_ref')}` `{report['worktree']['head_sha']}`",
        f"- Diff verified: `{report['diff_verification']['ok']}`",
        f"- Review decision: `{report.get('review_decision')}`",
        "",
        "## Unresolved Thread Assessments",
        "",
    ]
    if report["thread_assessments"]:
        for item in report["thread_assessments"]:
            location = f"{item.get('file') or '(no file)'}:{item.get('line') or '?'}"
            lines.extend(
                [
                    f"### {location}",
                    f"- Classification: `{item['classification']}`",
                    f"- URL: {item.get('comment_url') or '(unknown)'}",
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
                    "- Draft in-thread response:",
                    "```text",
                    item["draft_in_thread_response"],
                    "```",
                    "",
                ]
            )
    else:
        lines.extend(["- None", ""])

    lines.extend(["## Local Codex Review", ""])
    local_review = report["local_review"]
    lines.extend(
        [
            f"- Command: `{' '.join(local_review['command'])}`",
            f"- Return code: `{local_review['returncode']}`",
            f"- Strict JSON: `{local_review['strict_json']}`",
            f"- Findings: `{len(report['new_local_review_findings'])}`",
            f"- Requires escalated retry: `{local_review['requires_escalated_retry']}`",
            f"- Prompt passed to CLI: `{local_review.get('prompt_passed_to_cli')}`",
            "",
        ]
    )
    if local_review.get("prompt_limitation"):
        lines.extend([f"- Prompt limitation: {local_review['prompt_limitation']}", ""])
    if report["new_local_review_findings"]:
        for finding in report["new_local_review_findings"]:
            lines.append(f"- `{finding.get('path') or finding.get('file') or '(unknown)'}`: {finding.get('body') or finding}")
        lines.append("")
    elif local_review.get("raw_summary"):
        lines.extend(["```text", local_review["raw_summary"], "```", ""])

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
            "Unresolved thread assessments:",
            "1. <file:line> - <classification>",
            "   - Comment URL:",
            "   - Current-code assessment:",
            "   - Proposed fix or rationale:",
            "   - Planned commit:",
            "   - Draft inline response:",
            "",
            "New local-review findings:",
            "1. <finding or None>",
            "",
            "Proposed commits:",
            "1. <Change N>",
            "   - Files:",
            "   - Findings:",
            "   - Validation:",
            "",
            "Draft top-level responses:",
            "1. <exact target URL or None>",
            "   - Draft response:",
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
        out_dir = Path(args.out_dir).expanduser().resolve() if args.out_dir else default_out_dir(owner, repo, number)
        out_dir.mkdir(parents=True, exist_ok=True)
        lock_path = out_dir / "session.lock"
        lock_fd = acquire_lock(lock_path)

        context = fetch_context(args.pr_url, out_dir)
        worktree_state = ensure_pr_worktree(owner, repo, number, context["pr"], out_dir, args.worktree_root)
        worktree = Path(worktree_state["worktree"])
        diff_verification = verify_diff(
            worktree,
            worktree_state["base_sha"],
            worktree_state["head_sha"],
            context["diff"],
        )
        if not diff_verification["ok"]:
            raise ReportError("Local diff does not match fetched PR diff")

        review_config = resolve_review_config(worktree)
        local_review = run_local_review(
            args,
            out_dir,
            worktree,
            worktree_state["base_sha"],
            worktree_state["head_sha"],
            context["pr"],
            review_config,
        )
        remove_python_caches(worktree)
        ensure_clean_worktree(worktree)
        local_review_output = "\n".join(
            part for part in (local_review.pop("stdout", ""), local_review.pop("stderr", "")) if part
        )
        Path(local_review["output_file"]).write_text(
            local_review_output,
            encoding="utf-8",
        )

        report = build_report(
            args.pr_url,
            owner,
            repo,
            number,
            context,
            worktree_state,
            diff_verification,
            review_config,
            local_review,
        )
        write_json(out_dir / "review_report.json", report)
        write_markdown_report(out_dir / "review_report.md", report)
        worktree_state_path = out_dir / "worktree_state.json"
        write_json(
            worktree_state_path,
            {
                **worktree_state,
                "pr_url": args.pr_url,
                "lifecycle_state": "pre-approval-review",
                "lock_path": str(lock_path),
                "lock_released": True,
            },
        )
        print(
            json.dumps(
                {
                    "review_report": str(out_dir / "review_report.json"),
                    "review_report_md": str(out_dir / "review_report.md"),
                    "worktree_state": str(worktree_state_path),
                    "worktree": worktree_state["worktree"],
                    "branch": worktree_state["branch"],
                    "requires_escalated_retry": local_review["requires_escalated_retry"],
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
