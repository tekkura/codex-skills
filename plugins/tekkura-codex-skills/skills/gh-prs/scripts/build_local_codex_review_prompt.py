#!/usr/bin/env python3
"""Build a local Codex PR review prompt matching the shared workflow shape."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def build_prompt(args: argparse.Namespace) -> str:
    review_prompt_path = Path(args.review_prompt_path)
    pr_body_path = Path(args.pr_body_file)
    agents_path = Path(args.agents_path)
    milestone_description_path = (
        Path(args.milestone_description_file) if args.milestone_description_file else None
    )

    if not review_prompt_path.is_file():
        raise SystemExit(f"Missing Codex review prompt: {review_prompt_path}")
    if not pr_body_path.is_file():
        raise SystemExit(f"Missing PR body file: {pr_body_path}")
    if milestone_description_path and not milestone_description_path.is_file():
        raise SystemExit(f"Missing milestone description file: {milestone_description_path}")

    sections: list[str] = [read_text(review_prompt_path).rstrip(), ""]

    if agents_path.is_file():
        sections.extend(
            [
                "AGENTS instructions (from HEAD):",
                read_text(agents_path).rstrip(),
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
            "Review only PR changes between these verified endpoints:",
            f"- Base/head diff range: `git diff {args.base}...{args.head}`",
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
    parser.add_argument("--review-prompt-path", default=".github/codex/prompts/review.md")
    parser.add_argument("--milestone-title", default="")
    parser.add_argument("--milestone-description-file", default="")
    parser.add_argument("--agents-path", default="AGENTS.md")
    args = parser.parse_args()

    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(build_prompt(args), encoding="utf-8")
    print(output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
