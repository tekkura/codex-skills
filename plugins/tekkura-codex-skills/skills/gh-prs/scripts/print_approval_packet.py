#!/usr/bin/env python3
"""Print a concise PR approval packet summary."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("packet", help="Path to approval_packet.json")
    return parser.parse_args()


def load_packet(path: Path) -> dict[str, Any]:
    packet = json.loads(path.read_text(encoding="utf-8"))
    run_state_path = path.parent / "run_state.json"
    if not run_state_path.exists():
        raise ValueError(f"packet has no run state and may be stale: {run_state_path}")
    run_state = json.loads(run_state_path.read_text(encoding="utf-8"))
    if run_state.get("status") != "complete":
        raise ValueError(
            f"review generation is not complete (status={run_state.get('status')}); "
            "do not use existing packet artifacts"
        )
    if not packet.get("generation_id") or packet.get("generation_id") != run_state.get("generation_id"):
        raise ValueError("packet generation does not match the completed review run; do not use stale artifacts")
    return packet


def check_summary(pr_state: dict[str, Any]) -> str:
    counts = pr_state.get("required_check_counts") or {}
    return ", ".join(
        f"{name}={counts.get(name, 0)}"
        for name in ("success", "failed", "pending", "cancelled", "other")
    )


def print_section(title: str) -> None:
    print()
    print(title)
    print("-" * len(title))


def print_value(label: str, value: Any, indent: str = "   ") -> None:
    text = "" if value is None else str(value)
    print(f"{indent}{label}: {text}")


def print_block(label: str, value: Any, indent: str = "   ") -> None:
    print(f"{indent}{label}:")
    if isinstance(value, list):
        if not value:
            print(f"{indent}  ")
            return
        for item in value:
            print(f"{indent}  {item}")
        return

    text = "" if value is None else str(value)
    if not text:
        print(f"{indent}  ")
        return
    for line in text.splitlines():
        print(f"{indent}  {line}")


def main() -> int:
    args = parse_args()
    packet = load_packet(Path(args.packet).expanduser())
    pr = packet["pr_state"]

    print(f"PR: {pr['repository']} #{pr['number']} - {pr.get('title') or '(unknown title)'}")
    print(f"URL: {pr['url']}")
    print(f"Base/head: {pr.get('base_ref')} {pr.get('base_sha')} / {pr.get('head_ref')} {pr.get('head_sha')}")
    print(f"Review decision: {pr.get('review_decision')}")
    print(f"Required checks: {check_summary(pr)}")
    print(f"Diff verified: {packet.get('diff_verified')}")
    print(f"Canonical diff: {packet.get('canonical_diff_path')}")
    changed_files = packet.get("changed_files") or []
    print(f"Changed files: {', '.join(str(file) for file in changed_files) if changed_files else 'none'}")
    print(f"Worktree: {packet['worktree']['worktree']}")
    print(f"Worktree ownership: {packet['worktree'].get('ownership') or '(unknown)'}")
    dirty_state = packet["worktree"].get("dirty_state") or {}
    print(f"Worktree state: {dirty_state.get('classification') or 'unknown'}")
    if dirty_state.get("requires_agent_assessment"):
        print("WARNING: untracked files are present; assess their relevance before validation or edits.")
        for entry in dirty_state.get("untracked") or []:
            print(f"  {entry.get('code')} {entry.get('path')}")
    post_approval = packet.get("post_approval") or {}
    print(f"Artifact dir: {post_approval.get('artifact_dir')}")
    print(f"Reply body dir: {post_approval.get('reply_body_dir')}")
    print(f"Push command: {post_approval.get('push_command')}")
    print(f"Current-session prompt: {packet['current_session_review']['prompt_file']}")
    print(f"Inline replies required after approval: {'yes' if packet.get('unresolved_thread_assessments') else 'no'}")
    print(
        "Review-level responses require assessment: "
        f"{'yes' if packet.get('unresolved_review_summary_assessments') else 'no'}"
    )

    print_section("Unresolved Threads")
    threads = packet.get("unresolved_thread_assessments") or []
    if not threads:
        print("None")
    for index, item in enumerate(threads, start=1):
        print(f"{index}. {item.get('file') or '(no file)'}:{item.get('line') or '?'}")
        print_value("URL", item.get("comment_url") or "(unknown)")
        print_value("Review comment author", item.get("review_comment_author") or "(unknown)")
        print_value("Planned commit", item.get("planned_commit"))
        print_value("Original line", item.get("original_line"))
        print_block("Review comment", item.get("review_comment"))
        print_block("Current line excerpt", item.get("current_line_excerpt"))
        print_block("Base line excerpt", item.get("base_line_excerpt"))
        print_block("Assessment", item.get("current_code_assessment"))
        print_block("Fix/rationale", item.get("proposed_fix_or_rationale"))
        print_block(
            "Draft inline response",
            item.get("draft_inline_response") or item.get("draft_in_thread_response"),
        )

        comments = item.get("thread_comments") or []
        if comments:
            print("   Thread comments:")
            for comment in comments:
                print(f"   - {comment.get('url') or '(unknown)'}")
                print_block("Summary", comment.get("body_summary"), indent="     ")

    print_section("Unresolved Review-Level Change Requests")
    review_summaries = packet.get("unresolved_review_summary_assessments") or []
    if not review_summaries:
        print("None")
    for index, item in enumerate(review_summaries, start=1):
        print(f"{index}. Review {item.get('review_id') or '(unknown)'}")
        print_value("URL", item.get("review_url") or "(unknown)")
        print_value("Author", item.get("review_author") or "(unknown)")
        print_value("State", item.get("state") or "(unknown)")
        print_value("Commit", item.get("commit_id") or "(unknown)")
        print_value("Planned commit", item.get("planned_commit"))
        print_block("Review body", item.get("review_body"))
        print_block("Assessment", item.get("current_code_assessment"))
        print_block("Fix/rationale", item.get("proposed_fix_or_rationale"))
        print_block("Response route", item.get("response_route"))
        print_block("Draft top-level response", item.get("draft_top_level_response"))

    print_section("Proposed Commits")
    commits = packet.get("proposed_commits") or []
    if not commits:
        print("None")
    for item in commits:
        print(f"- {item.get('label')}: {item.get('purpose')}")
        files = item.get("files") or []
        if files:
            print(f"  Files: {', '.join(str(file) for file in files)}")
        findings = item.get("findings") or []
        if findings:
            print("  Findings:")
            for finding in findings:
                print(f"  - {finding}")
        validation = item.get("validation") or []
        if validation:
            print("  Validation:")
            for check in validation:
                print(f"  - {check}")

    print_section("Actionable Top-Level Responses")
    responses = packet.get("draft_top_level_responses") or []
    if not responses:
        print("None")
    for item in responses:
        print(f"- {item.get('source_url') or '(unknown)'}")
        print(f"  {item.get('body') or ''}")

    print_section("Non-Actionable Top-Level Targets")
    targets = packet.get("non_actionable_top_level_targets") or []
    if not targets:
        print("None")
    for item in targets:
        print(f"- {item.get('source_url') or '(unknown)'}: {item.get('reason')}")
        if item.get("body_summary"):
            print_block("Summary", item.get("body_summary"), indent="  ")

    print_section("Write Categories After Approval")
    categories = packet.get("write_categories_after_approval") or []
    if not categories:
        print("None")
    for item in categories:
        print(f"- {item}")

    print_section("Approval Request")
    print(packet.get("approval_request") or "")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, KeyError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        raise SystemExit(1)
