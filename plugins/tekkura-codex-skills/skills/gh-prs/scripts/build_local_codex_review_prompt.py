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
            "Review only the PR changes using:",
            f"git diff {args.base}...{args.head}",
            "",
            "For any inline comment, first find the exact line number with: nl -ba <file>.",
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
