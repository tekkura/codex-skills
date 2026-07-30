#!/usr/bin/env python3
"""Build a local Codex PR review prompt matching the shared workflow shape."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def build_prompt(args: argparse.Namespace) -> str:
    pr_body_path = Path(args.pr_body_file)
    shared_agents_path = Path(args.shared_agents_path)
    shared_pr_workflow_path = Path(args.shared_pr_workflow_path)
    repo_agents_path = Path(args.repo_agents_path)
    repo_review_policy_path = Path(args.repo_review_policy_path)
    milestone_description_path = (
        Path(args.milestone_description_file) if args.milestone_description_file else None
    )

    if not pr_body_path.is_file():
        raise SystemExit(f"Missing PR body file: {pr_body_path}")
    if not shared_agents_path.is_file():
        raise SystemExit(f"Missing shared AGENTS file: {shared_agents_path}")
    if not shared_pr_workflow_path.is_file():
        raise SystemExit(f"Missing shared PR workflow policy file: {shared_pr_workflow_path}")
    if milestone_description_path and not milestone_description_path.is_file():
        raise SystemExit(f"Missing milestone description file: {milestone_description_path}")

    sections: list[str] = [
        "You are Codex performing a GitHub PR review.",
        "",
        "Review focus:",
        "- Follow the shared PR workflow policy in `tekkura/.github`: https://github.com/tekkura/.github/blob/main/docs/pr-workflow.md",
        "- Follow repo-specific review guidance from `docs/codex-review-policy.md` when present. Otherwise fall back to any PR review guidance included from `AGENTS.md`.",
        "- Use the GitHub milestone description included in this prompt when one is provided.",
        "- If no milestone description is provided, review against repository guidance, the PR description, and the diff.",
        "- Only require the build check to pass unless repo-specific guidance explicitly requires more.",
        "- Do not require local migration guides, milestone guide files, or implementation-plan documents as PR requirements.",
        "",
        "Output format:",
        "Return strict JSON only (no code fences, no extra text).",
        "Schema:",
        "{",
        '  "summary": "markdown string summary of findings ordered by severity, include missing tests or validation gaps",',
        '  "comments": [',
        "    {",
        '      "path": "repo/relative/path.ext",',
        '      "line": 123,',
        '      "severity": "blocker|high|medium|low|info",',
        '      "body": "markdown string for inline comment"',
        "    }",
        "  ]",
        "}",
        "",
        "Use line numbers from the PR head (RIGHT side). If no inline comments, return an empty comments array.",
        "Do not mention build status or build checks in the summary or comments.",
        "If you emit inline comments, do not repeat them verbatim in the summary; summarize at a higher level.",
        "Do not ignore low-severity findings when they exist.",
        "Use line numbers from `nl -ba <file>` output for any inline comment you produce.",
        "",
    ]

    sections.extend(
        [
            "Shared AGENTS instructions (from tekkura/.github):",
            read_text(shared_agents_path).rstrip(),
            "",
            "Shared PR workflow policy (from tekkura/.github):",
            read_text(shared_pr_workflow_path).rstrip(),
            "",
        ]
    )

    if repo_agents_path.is_file():
        sections.extend(
            [
                "Repository AGENTS instructions (from PR HEAD):",
                read_text(repo_agents_path).rstrip(),
                "",
            ]
        )

    if repo_review_policy_path.is_file():
        sections.extend(
            [
                "Repository Codex review policy (from PR HEAD):",
                read_text(repo_review_policy_path).rstrip(),
                "",
            ]
        )

    if args.milestone_title and milestone_description_path:
        sections.extend(
            [
                f"Milestone description (from GitHub): {args.milestone_title}",
                read_text(milestone_description_path).rstrip(),
                "",
            ]
        )
    elif args.milestone_title:
        sections.extend(
            [
                f"Milestone description (from GitHub): {args.milestone_title}",
                "(empty)",
                "",
            ]
        )
    else:
        sections.extend(
            [
                "Milestone description: no milestone is assigned to this PR. Review against AGENTS.md, the PR description, and the diff.",
                "",
            ]
        )

    sections.extend(
        [
            "PR description (from GitHub):",
            read_text(pr_body_path).rstrip(),
            "",
            "Review only the PR changes using:",
            f"git diff {args.base}...{args.head}",
            "- Prefer the approval packet, changed-file list, and direct file reads in the prepared worktree; run a full git diff only when the packet and file reads are insufficient for a specific question.",
            "",
            "Local current-session execution override:",
            "- The approval packet already contains current/base excerpts for unresolved comments.",
            "- This local override supersedes earlier prompt text that suggests `nl -ba`, shell pipelines, command chains, or inline Python snippets for line lookup.",
            "- Prefer packet excerpts and direct file reads. If an exact line is still missing, inspect the file directly from the prepared worktree without shell pipelines.",
            "",
        ]
    )
    return "\n".join(sections)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pr-body-file", required=True)
    parser.add_argument("--base", required=True)
    parser.add_argument("--head", default="HEAD")
    parser.add_argument("--output", default="/tmp/codex-pr-review-prompt.md")
    parser.add_argument("--milestone-title", default="")
    parser.add_argument("--milestone-description-file", default="")
    parser.add_argument("--shared-agents-path", required=True)
    parser.add_argument("--shared-pr-workflow-path", required=True)
    parser.add_argument("--repo-agents-path", default="AGENTS.md")
    parser.add_argument("--repo-review-policy-path", default="docs/codex-review-policy.md")
    args = parser.parse_args()

    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(build_prompt(args), encoding="utf-8")
    print(output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
