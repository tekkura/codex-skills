from __future__ import annotations

import importlib.util
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch


SKILL_DIR = Path(__file__).resolve().parents[1]


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


fetcher = load_module("fetch_pr_context", SKILL_DIR / "scripts" / "fetch_pr_context.py")
review = load_module("review_pr_for_approval", SKILL_DIR / "scripts" / "review_pr_for_approval.py")
printer = load_module("print_approval_packet_change_requests", SKILL_DIR / "scripts" / "print_approval_packet.py")


def github_review(
    review_id: int,
    state: str,
    body: str,
    submitted_at: str,
    *,
    author: str = "github-actions[bot]",
    commit_id: str = "head-sha",
) -> dict:
    return {
        "id": review_id,
        "node_id": f"node-{review_id}",
        "user": {"login": author},
        "state": state,
        "body": body,
        "submitted_at": submitted_at,
        "commit_id": commit_id,
        "html_url": f"https://github.com/owner/repo/pull/1#pullrequestreview-{review_id}",
    }


class ReviewChangeRequestTests(unittest.TestCase):
    def test_latest_change_request_without_inline_position_is_actionable(self) -> None:
        body = "High: handshake drops a response.\n\nLow: mock returns ACK."
        source = github_review(20, "CHANGES_REQUESTED", body, "2026-09-10T11:20:39Z")
        reviews = fetcher.summarize_reviews([source])
        summary = {
            "reviews": reviews,
            "review_summary_items": [
                {
                    "source": "reviews",
                    "id": source["id"],
                    "author": source["user"]["login"],
                    "state": source["state"],
                    "commit_id": source["commit_id"],
                    "html_url": source["html_url"],
                    "body": body,
                }
            ],
        }

        assessments, responses, historical = review.classify_review_summaries(summary, 1)

        self.assertEqual(len(assessments), 1)
        self.assertEqual(assessments[0]["review_body"], body)
        self.assertEqual(assessments[0]["commit_id"], "head-sha")
        self.assertIn("High: handshake", assessments[0]["review_body"])
        self.assertIn("Low: mock", assessments[0]["review_body"])
        self.assertEqual(len(responses), 1)
        self.assertTrue(responses[0]["body"].startswith("#codex-reply\n"))
        self.assertEqual(historical, [])

    def test_latest_change_request_with_unresolved_inline_thread_is_not_top_level_actionable(self) -> None:
        body = "No blocking findings; one low-severity documentation accuracy issue."
        source = github_review(20, "CHANGES_REQUESTED", body, "2026-09-10T11:20:39Z")
        reviews = fetcher.summarize_reviews([source])
        summary = {
            "reviews": reviews,
            "unresolved_threads": [
                {
                    "review_id": 20,
                    "author": "github-actions[bot]",
                    "body": "The documented byte value is 0xFE, but SOH is 0x01.",
                }
            ],
            "review_summary_items": [
                {
                    "source": "reviews",
                    "id": source["id"],
                    "author": source["user"]["login"],
                    "state": source["state"],
                    "commit_id": source["commit_id"],
                    "html_url": source["html_url"],
                    "body": body,
                }
            ],
        }

        assessments, responses, historical = review.classify_review_summaries(summary, 1)

        self.assertEqual(assessments, [])
        self.assertEqual(responses, [])
        self.assertEqual(historical[0]["reason"], "covered by unresolved inline review threads from the same review")

    def test_later_approval_supersedes_older_change_request(self) -> None:
        older = github_review(20, "CHANGES_REQUESTED", "Fix the handshake.", "2026-09-10T10:00:00Z")
        newer = github_review(21, "APPROVED", "Looks good.", "2026-09-10T12:00:00Z")
        reviews = fetcher.summarize_reviews([newer, older])
        summary = {
            "reviews": reviews,
            "review_summary_items": [
                {
                    "source": "reviews",
                    "id": item["id"],
                    "state": item["state"],
                    "html_url": item["html_url"],
                    "body": item["body"],
                }
                for item in (older, newer)
            ],
        }

        assessments, responses, historical = review.classify_review_summaries(summary, 1)

        self.assertEqual(reviews["latest_by_author"][0]["id"], 21)
        self.assertEqual(reviews["changes_requested"], [])
        self.assertEqual(assessments, [])
        self.assertEqual(responses, [])
        self.assertEqual(
            next(item["reason"] for item in historical if item["source_url"] == older["html_url"]),
            "superseded by a later review from the same author",
        )

    def test_latest_change_request_on_older_commit_still_requires_assessment(self) -> None:
        source = github_review(
            30,
            "CHANGES_REQUESTED",
            "Verify whether this remains unresolved.",
            "2026-09-10T12:00:00Z",
            author="human-reviewer",
            commit_id="older-sha",
        )
        summary = {
            "reviews": fetcher.summarize_reviews([source]),
            "review_summary_items": [],
        }

        assessments, responses, _ = review.classify_review_summaries(summary, 3)

        self.assertEqual(assessments[0]["commit_id"], "older-sha")
        self.assertEqual(assessments[0]["planned_commit"], "Change 3")
        self.assertFalse(responses[0]["body"].startswith("#codex-reply"))

    def test_later_comment_does_not_supersede_change_request(self) -> None:
        change_request = github_review(
            31,
            "CHANGES_REQUESTED",
            "Fix this.",
            "2026-09-10T10:00:00Z",
        )
        comment = github_review(32, "COMMENTED", "Additional context.", "2026-09-10T12:00:00Z")

        reviews = fetcher.summarize_reviews([change_request, comment])

        self.assertEqual(reviews["latest_by_author"][0]["id"], 32)
        self.assertEqual(reviews["latest_decision_by_author"][0]["id"], 31)
        self.assertEqual(reviews["changes_requested"][0]["id"], 31)

    def test_collected_review_preserves_commit_id(self) -> None:
        source = github_review(40, "CHANGES_REQUESTED", "Fix this.", "2026-09-10T12:00:00Z")

        items = fetcher.collect_codex_review_items([source], [], [], [])

        self.assertEqual(items[0]["commit_id"], "head-sha")

    def test_trigger_only_and_informational_reviews_are_not_actionable(self) -> None:
        trigger = github_review(50, "COMMENTED", "#codex-review", "2026-09-10T10:00:00Z")
        informational = github_review(51, "COMMENTED", "No blocking findings.", "2026-09-10T11:00:00Z")
        summary = {
            "reviews": fetcher.summarize_reviews([trigger, informational]),
            "review_summary_items": [
                {
                    "source": "reviews",
                    "id": item["id"],
                    "state": item["state"],
                    "html_url": item["html_url"],
                    "body": item["body"],
                }
                for item in (trigger, informational)
            ],
        }

        assessments, responses, historical = review.classify_review_summaries(summary, 1)

        self.assertEqual(assessments, [])
        self.assertEqual(responses, [])
        self.assertEqual(historical[0]["reason"], "empty or trigger-only body")
        self.assertEqual(historical[1]["reason"], "review-summary context; latest review does not request changes")

    def test_packet_printer_exposes_complete_change_request_body(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            packet_path = Path(temporary) / "approval_packet.json"
            run_state_path = Path(temporary) / "run_state.json"
            body = "High: handshake drops a response.\n\nLow: mock returns ACK."
            packet = {
                "generation_id": "generation",
                "pr_state": {
                    "repository": "owner/repo",
                    "number": 1,
                    "title": "Test",
                    "url": "https://github.com/owner/repo/pull/1",
                    "base_ref": "main",
                    "base_sha": "base",
                    "head_ref": "feature",
                    "head_sha": "head",
                    "review_decision": "CHANGES_REQUESTED",
                    "required_check_counts": {},
                },
                "worktree": {"worktree": temporary, "dirty_state": {}},
                "post_approval": {},
                "current_session_review": {"prompt_file": "prompt.md"},
                "unresolved_review_summary_assessments": [
                    {
                        "review_id": 20,
                        "review_url": "https://github.com/owner/repo/pull/1#pullrequestreview-20",
                        "review_author": "github-actions[bot]",
                        "state": "CHANGES_REQUESTED",
                        "commit_id": "head",
                        "planned_commit": "Change 1",
                        "review_body": body,
                    }
                ],
            }
            packet_path.write_text(json.dumps(packet), encoding="utf-8")
            run_state_path.write_text(
                json.dumps({"generation_id": "generation", "status": "complete"}),
                encoding="utf-8",
            )
            output = io.StringIO()

            with patch.object(sys, "argv", ["print_approval_packet.py", str(packet_path)]), redirect_stdout(output):
                self.assertEqual(printer.main(), 0)

            self.assertIn("High: handshake drops a response.", output.getvalue())
            self.assertIn("Low: mock returns ACK.", output.getvalue())


if __name__ == "__main__":
    unittest.main()
