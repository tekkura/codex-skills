#!/usr/bin/env python3
"""
Fetch complete GitHub PR context for a pull request URL.

Outputs:
- pr.json
- reviews.json
- review_comments.json
- review_threads.json
- issue_comments.json
- pr.diff
- codex_review_items.json
- review_summary.json
- review_summary.md
- manifest.json
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any


PR_URL_RE = re.compile(
    r"^https?://github\.com/(?P<owner>[^/]+)/(?P<repo>[^/]+)/pull/(?P<number>\d+)(?:/.*)?$"
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pr_url", help="GitHub pull request URL")
    parser.add_argument(
        "--out-dir",
        help="Directory to write artifacts to. Defaults to tmp/gh-prs/<owner>-<repo>-pr-<number>",
    )
    return parser.parse_args()


def parse_pr_url(pr_url: str) -> tuple[str, str, int]:
    match = PR_URL_RE.match(pr_url)
    if not match:
        raise ValueError(f"Unsupported PR URL: {pr_url}")
    owner = match.group("owner")
    repo = match.group("repo")
    number = int(match.group("number"))
    return owner, repo, number


def ensure_out_dir(owner: str, repo: str, number: int, explicit: str | None) -> Path:
    if explicit:
        path = Path(explicit).expanduser().resolve()
    else:
        path = (Path.cwd() / "tmp" / "gh-prs" / f"{owner}-{repo}-pr-{number}").resolve()
    path.mkdir(parents=True, exist_ok=True)
    return path


def gh_available() -> bool:
    return shutil.which("gh") is not None


def run_gh_json(endpoint: str) -> Any:
    page = 1
    results: list[Any] = []
    saw_list = False

    while True:
        separator = "&" if "?" in endpoint else "?"
        paged_endpoint = f"{endpoint}{separator}per_page=100&page={page}"
        proc = subprocess.run(
            ["gh", "api", paged_endpoint],
            check=True,
            capture_output=True,
            text=True,
        )
        payload = json.loads(proc.stdout)
        if isinstance(payload, list):
            saw_list = True
            if not payload:
                break
            results.extend(payload)
            if len(payload) < 100:
                break
            page += 1
            continue
        if page > 1:
            break
        return payload

    if saw_list:
        return results
    return results


def run_gh_text(endpoint: str, accept: str) -> str:
    proc = subprocess.run(
        ["gh", "api", "-H", f"Accept: {accept}", endpoint],
        check=True,
        capture_output=True,
        text=True,
    )
    return proc.stdout


def run_gh_pr_view(owner: str, repo: str, number: int) -> dict[str, Any]:
    proc = subprocess.run(
        [
            "gh",
            "pr",
            "view",
            str(number),
            "--repo",
            f"{owner}/{repo}",
            "--json",
            "baseRefName,body,headRefName,headRefOid,milestone,reviewDecision,statusCheckRollup,url",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(proc.stdout)


def run_gh_graphql(query: str, fields: dict[str, str | None]) -> Any:
    args = ["gh", "api", "graphql", "-f", f"query={query}"]
    for key, value in fields.items():
        if value is None:
            continue
        args.extend(["-F", f"{key}={value}"])
    proc = subprocess.run(
        args,
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(proc.stdout)


def actor_login(item: dict[str, Any]) -> str:
    return str((item.get("user") or {}).get("login") or "").strip()


def body_text(item: dict[str, Any]) -> str:
    for key in ("body", "body_text"):
        value = item.get(key)
        if isinstance(value, str):
            return value
    return ""


def is_codex_review_item(item: dict[str, Any]) -> bool:
    login = actor_login(item).lower().replace("_", "-")
    body = body_text(item).lower()
    return (
        "codex-review" in login
        or login == "github-actions[bot]"
        or body.lstrip().startswith("#codex-review")
        or "codex-review" in body
    )


def author_login(item: dict[str, Any]) -> str:
    author = item.get("author")
    if isinstance(author, dict):
        return str(author.get("login") or "").strip()
    return actor_login(item)


def short_text(text: str, limit: int = 240) -> str:
    collapsed = " ".join(text.strip().split())
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[: limit - 1].rstrip() + "..."


def verdict_from_body(body: str) -> str | None:
    match = re.search(
        r"Codex follow-up verdict:\s*\*\*(AGREE|DISAGREE|NEEDS_INFO)\*\*",
        body,
        flags=re.IGNORECASE,
    )
    if match:
        return match.group(1).upper()
    return None


def is_codex_reply(body: str) -> bool:
    return body.lstrip().lower().startswith("#codex-reply")


def thread_last_comment(thread: dict[str, Any]) -> dict[str, Any]:
    comments = ((thread.get("comments") or {}).get("nodes") or [])
    if not comments:
        return {}
    return comments[-1] or comments[0] or {}


def normalize_review_thread(thread: dict[str, Any]) -> dict[str, Any]:
    comments = ((thread.get("comments") or {}).get("nodes") or [])
    last = comments[-1] if comments else {}
    first = comments[0] if comments else {}
    last_verdict = None
    reply_count = 0
    latest_reply = None
    normalized_comments = []
    for comment in comments:
        body = comment.get("body") or ""
        verdict = verdict_from_body(body)
        if verdict:
            last_verdict = verdict
        if is_codex_reply(body):
            reply_count += 1
            latest_reply = comment
        normalized_comments.append(
            {
                "id": comment.get("databaseId"),
                "node_id": comment.get("id"),
                "author": author_login(comment),
                "body": body,
                "body_summary": short_text(body),
                "path": comment.get("path") or "",
                "line": comment.get("line") or comment.get("originalLine"),
                "original_line": comment.get("originalLine"),
                "url": comment.get("url"),
                "codex_reply": is_codex_reply(body),
                "codex_verdict": verdict,
            }
        )
    author = author_login(first)
    path = first.get("path") or last.get("path") or ""
    line = first.get("line") or first.get("originalLine") or last.get("line") or last.get("originalLine")
    action = "none"
    if not bool(thread.get("isResolved")):
        if last_verdict == "AGREE":
            action = "resolve_thread"
        elif last_verdict in ("DISAGREE", "NEEDS_INFO"):
            action = "needs_followup_fix"
        elif latest_reply is not None:
            action = "awaiting_verdict"
        elif is_codex_review_item({"user": {"login": author}, "body": first.get("body") or ""}):
            action = "needs_codex_reply"
        else:
            action = "needs_review"
    return {
        "thread_id": thread.get("id"),
        "is_resolved": bool(thread.get("isResolved")),
        "comment_id": first.get("databaseId") or last.get("databaseId"),
        "comment_node_id": first.get("id") or last.get("id"),
        "author": author,
        "body": first.get("body") or last.get("body") or "",
        "body_summary": short_text(first.get("body") or last.get("body") or ""),
        "path": path,
        "line": line,
        "original_line": first.get("originalLine") or last.get("originalLine"),
        "url": first.get("url") or last.get("url"),
        "comments": normalized_comments,
        "reply_count": reply_count,
        "latest_codex_reply_id": latest_reply.get("databaseId") if latest_reply else None,
        "codex_verdict": last_verdict,
        "suggested_action": action,
    }


def collect_unresolved_codex_threads(review_threads: list[dict[str, Any]]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for thread in review_threads:
        normalized = normalize_review_thread(thread)
        if normalized["is_resolved"]:
            continue
        review_item = {
            "user": {"login": normalized["author"]},
            "body": normalized["body"],
        }
        if not is_codex_review_item(review_item):
            continue
        items.append(
            {
                "source": "review_threads",
                "id": normalized["comment_id"],
                "node_id": normalized["comment_node_id"],
                "thread_id": normalized["thread_id"],
                "author": normalized["author"],
                "html_url": normalized["url"],
                "path": normalized["path"],
                "line": normalized["line"],
                "original_line": normalized["original_line"],
                "is_resolved": normalized["is_resolved"],
                "body": normalized["body"],
            }
        )
    return items


def collect_codex_review_items(
    reviews: list[dict[str, Any]],
    review_comments: list[dict[str, Any]],
    issue_comments: list[dict[str, Any]],
    review_threads: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for source_name, source_items in (
        ("reviews", reviews),
        ("review_comments", review_comments),
        ("issue_comments", issue_comments),
    ):
        for item in source_items:
            if not is_codex_review_item(item):
                continue
            items.append(
                {
                    "source": source_name,
                    "id": item.get("id"),
                    "node_id": item.get("node_id"),
                    "author": actor_login(item),
                    "html_url": item.get("html_url"),
                    "path": item.get("path"),
                    "position": item.get("position"),
                    "line": item.get("line"),
                    "side": item.get("side"),
                    "state": item.get("state"),
                    "submitted_at": item.get("submitted_at"),
                    "body": body_text(item),
                }
            )
    items.extend(collect_unresolved_codex_threads(review_threads))
    return items


def check_name(check: dict[str, Any]) -> str:
    return str(check.get("name") or check.get("context") or check.get("workflowName") or "").strip()


def check_bucket(check: dict[str, Any]) -> str:
    status = str(check.get("status") or "").upper()
    conclusion = str(check.get("conclusion") or "").upper()
    if status and status != "COMPLETED":
        return "pending"
    if conclusion == "SUCCESS":
        return "success"
    if conclusion in ("FAILURE", "TIMED_OUT", "ACTION_REQUIRED", "STARTUP_FAILURE"):
        return "failed"
    if conclusion == "CANCELLED":
        return "cancelled"
    if conclusion:
        return "other"
    return "pending"


def summarize_checks(pr: dict[str, Any]) -> dict[str, Any]:
    rollup = pr.get("statusCheckRollup")
    checks = rollup if isinstance(rollup, list) else []
    grouped: dict[str, list[dict[str, Any]]] = {
        "failed": [],
        "cancelled": [],
        "pending": [],
        "success": [],
        "other": [],
    }
    for check in checks:
        if not isinstance(check, dict):
            continue
        bucket = check_bucket(check)
        grouped[bucket].append(
            {
                "name": check_name(check),
                "workflow": check.get("workflowName"),
                "status": check.get("status"),
                "conclusion": check.get("conclusion"),
                "details_url": check.get("detailsUrl"),
                "started_at": check.get("startedAt"),
                "completed_at": check.get("completedAt"),
            }
        )
    return {
        "counts": {name: len(items) for name, items in grouped.items()},
        "groups": grouped,
    }


def merge_pr_view_fields(pr: dict[str, Any], pr_view: dict[str, Any]) -> dict[str, Any]:
    merged = dict(pr)
    if pr_view.get("body") is not None:
        merged["body"] = pr_view.get("body")
    if pr_view.get("milestone") is not None:
        merged["milestone"] = pr_view.get("milestone")
    merged["reviewDecision"] = pr_view.get("reviewDecision")
    merged["statusCheckRollup"] = pr_view.get("statusCheckRollup") or []
    if pr_view.get("url"):
        merged["html_url"] = pr_view.get("url")

    base = dict(merged.get("base") or {})
    if pr_view.get("baseRefName"):
        base["ref"] = pr_view.get("baseRefName")
    merged["base"] = base

    head = dict(merged.get("head") or {})
    if pr_view.get("headRefName"):
        head["ref"] = pr_view.get("headRefName")
    if pr_view.get("headRefOid"):
        head["sha"] = pr_view.get("headRefOid")
    merged["head"] = head
    return merged


def review_state(review: dict[str, Any]) -> str:
    return str(review.get("state") or "").upper()


def summarize_reviews(reviews: list[dict[str, Any]]) -> dict[str, Any]:
    latest_by_author: dict[str, dict[str, Any]] = {}
    for review in reviews:
        author = actor_login(review)
        if not author:
            continue
        latest_by_author[author] = {
            "id": review.get("id"),
            "node_id": review.get("node_id"),
            "author": author,
            "state": review_state(review),
            "submitted_at": review.get("submitted_at"),
            "commit_id": review.get("commit_id"),
            "html_url": review.get("html_url"),
            "body_summary": short_text(body_text(review)),
        }
    return {
        "latest_by_author": sorted(latest_by_author.values(), key=lambda item: item["author"]),
        "changes_requested": [
            item for item in latest_by_author.values() if item.get("state") == "CHANGES_REQUESTED"
        ],
    }


def build_review_summary(payload: dict[str, Any], codex_review_items: list[dict[str, Any]]) -> dict[str, Any]:
    pr = payload["pr"]
    normalized_threads = [normalize_review_thread(thread) for thread in payload["review_threads"]]
    unresolved_threads = [thread for thread in normalized_threads if not thread["is_resolved"]]
    unresolved_codex_threads = [
        thread
        for thread in unresolved_threads
        if is_codex_review_item({"user": {"login": thread["author"]}, "body": thread["body"]})
    ]
    review_summary_items = [
        item
        for item in codex_review_items
        if item.get("source") in ("reviews", "issue_comments")
    ]
    actions: list[dict[str, Any]] = []
    for thread in unresolved_codex_threads:
        action = thread["suggested_action"]
        if action != "none":
            actions.append(
                {
                    "type": action,
                    "target": "review_thread",
                    "thread_id": thread["thread_id"],
                    "comment_id": thread["comment_id"],
                    "path": thread["path"],
                    "line": thread["line"],
                    "url": thread["url"],
                    "body_summary": thread["body_summary"],
                }
            )
    check_summary = summarize_checks(pr)
    for bucket in ("failed", "cancelled"):
        for check in check_summary["groups"][bucket]:
            actions.append(
                {
                    "type": f"{bucket}_check",
                    "target": "check",
                    "name": check["name"],
                    "workflow": check["workflow"],
                    "details_url": check["details_url"],
                }
            )
    return {
        "pr": {
            "number": pr.get("number"),
            "title": pr.get("title"),
            "url": pr.get("html_url"),
            "state": pr.get("state"),
            "draft": pr.get("draft"),
            "base_ref": pr.get("base", {}).get("ref") if isinstance(pr.get("base"), dict) else None,
            "head_ref": pr.get("head", {}).get("ref") if isinstance(pr.get("head"), dict) else None,
            "head_sha": pr.get("head", {}).get("sha") if isinstance(pr.get("head"), dict) else None,
            "review_decision": pr.get("reviewDecision"),
            "milestone": pr.get("milestone"),
        },
        "counts": {
            "reviews": len(payload["reviews"]),
            "review_comments": len(payload["review_comments"]),
            "review_threads": len(payload["review_threads"]),
            "unresolved_threads": len(unresolved_threads),
            "unresolved_codex_threads": len(unresolved_codex_threads),
            "issue_comments": len(payload["issue_comments"]),
            "codex_review_items": len(codex_review_items),
            "review_summary_items": len(review_summary_items),
        },
        "checks": check_summary,
        "reviews": summarize_reviews(payload["reviews"]),
        "unresolved_threads": unresolved_threads,
        "unresolved_codex_threads": unresolved_codex_threads,
        "review_summary_items": review_summary_items,
        "suggested_actions": actions,
    }


def markdown_link(text: str, url: str | None) -> str:
    if url:
        return f"[{text}]({url})"
    return text


def write_review_summary_md(path: Path, summary: dict[str, Any]) -> None:
    pr = summary["pr"]
    lines = [
        f"# PR Review Summary: #{pr.get('number')} {pr.get('title') or ''}".rstrip(),
        "",
        f"- URL: {pr.get('url') or '(unknown)'}",
        f"- Base: `{pr.get('base_ref') or '(unknown)'}`",
        f"- Head: `{pr.get('head_ref') or '(unknown)'}` `{pr.get('head_sha') or '(unknown)'}`",
        f"- State: `{pr.get('state')}` draft=`{pr.get('draft')}` reviewDecision=`{pr.get('review_decision')}`",
        "",
        "## Counts",
        "",
    ]
    for key, value in summary["counts"].items():
        lines.append(f"- {key}: {value}")
    lines.extend(["", "## Checks", ""])
    for bucket in ("failed", "cancelled", "pending", "success", "other"):
        checks = summary["checks"]["groups"][bucket]
        if not checks:
            continue
        lines.append(f"### {bucket.title()}")
        for check in checks:
            label = check["name"] or check["workflow"] or "(unnamed check)"
            details = markdown_link(label, check.get("details_url"))
            lines.append(f"- {details}: status=`{check.get('status')}` conclusion=`{check.get('conclusion')}`")
        lines.append("")
    lines.extend(["## Unresolved Codex Review Threads", ""])
    if summary["unresolved_codex_threads"]:
        for thread in summary["unresolved_codex_threads"]:
            target = f"{thread.get('path') or '(no path)'}:{thread.get('line') or '?'}"
            lines.extend(
                [
                    f"### {markdown_link(target, thread.get('url'))}",
                    f"- thread_id: `{thread.get('thread_id')}`",
                    f"- comment_id: `{thread.get('comment_id')}`",
                    f"- author: `{thread.get('author')}`",
                    f"- suggested_action: `{thread.get('suggested_action')}`",
                    f"- codex_verdict: `{thread.get('codex_verdict')}`",
                    f"- summary: {thread.get('body_summary') or ''}",
                    "",
                ]
            )
    else:
        lines.append("- None")
        lines.append("")
    lines.extend(["## Review Summary Items", ""])
    if summary["review_summary_items"]:
        for item in summary["review_summary_items"]:
            lines.append(
                f"- {item.get('source')} {markdown_link(str(item.get('id')), item.get('html_url'))}: "
                f"{short_text(item.get('body') or '')}"
            )
    else:
        lines.append("- None")
    lines.extend(["", "## Suggested Actions", ""])
    if summary["suggested_actions"]:
        for action in summary["suggested_actions"]:
            if action["target"] == "review_thread":
                label = f"{action.get('path') or '(no path)'}:{action.get('line') or '?'}"
                lines.append(
                    f"- `{action['type']}` for {markdown_link(label, action.get('url'))}: "
                    f"{action.get('body_summary') or ''}"
                )
            else:
                lines.append(
                    f"- `{action['type']}` for check `{action.get('name') or action.get('workflow')}`"
                )
    else:
        lines.append("- None")
    lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")


REVIEW_THREADS_QUERY = """
query($owner: String!, $repo: String!, $number: Int!, $after: String) {
  repository(owner: $owner, name: $repo) {
    pullRequest(number: $number) {
      reviewThreads(first: 100, after: $after) {
        pageInfo {
          hasNextPage
          endCursor
        }
        nodes {
          id
          isResolved
          comments(first: 100) {
            nodes {
              id
              databaseId
              body
              path
              line
              originalLine
              url
              author {
                login
              }
            }
          }
        }
      }
    }
  }
}
"""


def fetch_review_threads_gh(owner: str, repo: str, number: int) -> list[dict[str, Any]]:
    threads: list[dict[str, Any]] = []
    after: str | None = None
    while True:
        payload = run_gh_graphql(
            REVIEW_THREADS_QUERY,
            {
                "owner": owner,
                "repo": repo,
                "number": str(number),
                "after": after,
            },
        )
        review_threads = (
            payload.get("data", {})
            .get("repository", {})
            .get("pullRequest", {})
            .get("reviewThreads", {})
        )
        threads.extend(review_threads.get("nodes") or [])
        page_info = review_threads.get("pageInfo") or {}
        if not page_info.get("hasNextPage"):
            break
        after = page_info.get("endCursor") or None
    return threads


def fetch_with_gh(owner: str, repo: str, number: int) -> dict[str, Any]:
    base = f"repos/{owner}/{repo}"
    pr = run_gh_json(f"{base}/pulls/{number}")
    pr_view = run_gh_pr_view(owner, repo, number)
    return {
        "transport": "gh",
        "pr": merge_pr_view_fields(pr, pr_view),
        "reviews": run_gh_json(f"{base}/pulls/{number}/reviews"),
        "review_comments": run_gh_json(f"{base}/pulls/{number}/comments"),
        "review_threads": fetch_review_threads_gh(owner, repo, number),
        "issue_comments": run_gh_json(f"{base}/issues/{number}/comments"),
        "diff": run_gh_text(f"{base}/pulls/{number}", "application/vnd.github.v3.diff"),
    }


def write_json(path: Path, payload: Any) -> None:
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def main() -> int:
    args = parse_args()
    try:
        owner, repo, number = parse_pr_url(args.pr_url)
        out_dir = ensure_out_dir(owner, repo, number, args.out_dir)

        if not gh_available():
            raise RuntimeError("gh is required for GitHub PR context fetches")

        try:
            payload = fetch_with_gh(owner, repo, number)
        except subprocess.CalledProcessError as exc:
            stderr = exc.stderr.strip() if exc.stderr else str(exc)
            raise RuntimeError(f"gh api failed: {stderr}") from exc

        codex_review_items = collect_codex_review_items(
            reviews=payload["reviews"],
            review_comments=payload["review_comments"],
            issue_comments=payload["issue_comments"],
            review_threads=payload["review_threads"],
        )
        review_summary = build_review_summary(payload, codex_review_items)

        write_json(out_dir / "pr.json", payload["pr"])
        write_json(out_dir / "reviews.json", payload["reviews"])
        write_json(out_dir / "review_comments.json", payload["review_comments"])
        write_json(out_dir / "review_threads.json", payload["review_threads"])
        write_json(out_dir / "issue_comments.json", payload["issue_comments"])
        write_json(out_dir / "codex_review_items.json", codex_review_items)
        write_json(out_dir / "review_summary.json", review_summary)
        write_review_summary_md(out_dir / "review_summary.md", review_summary)
        (out_dir / "pr.diff").write_text(payload["diff"], encoding="utf-8")

        manifest = {
            "pr_url": args.pr_url,
            "owner": owner,
            "repo": repo,
            "number": number,
            "transport": payload["transport"],
            "artifacts": {
                "pr": str(out_dir / "pr.json"),
                "reviews": str(out_dir / "reviews.json"),
                "review_comments": str(out_dir / "review_comments.json"),
                "review_threads": str(out_dir / "review_threads.json"),
                "issue_comments": str(out_dir / "issue_comments.json"),
                "diff": str(out_dir / "pr.diff"),
                "codex_review_items": str(out_dir / "codex_review_items.json"),
                "review_summary": str(out_dir / "review_summary.json"),
                "review_summary_md": str(out_dir / "review_summary.md"),
            },
            "counts": {
                "reviews": len(payload["reviews"]),
                "review_comments": len(payload["review_comments"]),
                "review_threads": len(payload["review_threads"]),
                "issue_comments": len(payload["issue_comments"]),
                "codex_review_items": len(codex_review_items),
                "unresolved_threads": review_summary["counts"]["unresolved_threads"],
                "unresolved_codex_threads": review_summary["counts"]["unresolved_codex_threads"],
                "suggested_actions": len(review_summary["suggested_actions"]),
            },
        }
        write_json(out_dir / "manifest.json", manifest)
        print(json.dumps(manifest, indent=2, sort_keys=True))
        return 0
    except (ValueError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
