from __future__ import annotations

import importlib.util
import json
import subprocess
import tempfile
import unittest
from pathlib import Path


SKILL_DIR = Path(__file__).resolve().parents[1]


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


review = load_module("review_pr_for_approval", SKILL_DIR / "scripts" / "review_pr_for_approval.py")
printer = load_module("print_approval_packet", SKILL_DIR / "scripts" / "print_approval_packet.py")


def git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )
    return proc.stdout.strip()


class WorktreeLifecycleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.repo = Path(self.temporary.name) / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-b", "feature")
        git(self.repo, "config", "user.name", "Test User")
        git(self.repo, "config", "user.email", "test@example.com")
        (self.repo / "tracked.txt").write_text("initial\n", encoding="utf-8")
        git(self.repo, "add", "tracked.txt")
        git(self.repo, "commit", "-m", "initial")
        self.head = git(self.repo, "rev-parse", "HEAD")

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def pr(self, head_sha: str | None = None, head_ref: str = "feature") -> dict:
        return {
            "base": {"sha": self.head, "ref": "main"},
            "head": {"sha": head_sha or self.head, "ref": head_ref},
        }

    def test_reuses_existing_branch_worktree_at_exact_head(self) -> None:
        status = review.worktree_status(self.repo)
        state = review.ensure_pr_worktree(
            "owner",
            "repo",
            1,
            self.pr(),
            self.repo / "artifacts",
            None,
            self.repo,
            "origin",
            status,
        )

        self.assertEqual(state["worktree"], str(self.repo.resolve()))
        self.assertEqual(state["ownership"], "reused")
        self.assertEqual(state["dirty_state"]["classification"], "clean")
        self.assertFalse((self.repo / "artifacts" / "worktree").exists())

    def test_tracked_changes_block_reuse_without_cleaning(self) -> None:
        (self.repo / "tracked.txt").write_text("changed\n", encoding="utf-8")
        status = review.worktree_status(self.repo)

        with self.assertRaisesRegex(review.ReportError, "Do not clean, reset, stash"):
            review.ensure_pr_worktree(
                "owner",
                "repo",
                1,
                self.pr(),
                self.repo / "artifacts",
                None,
                self.repo,
                "origin",
                status,
            )

        self.assertEqual((self.repo / "tracked.txt").read_text(encoding="utf-8"), "changed\n")

    def test_untracked_files_are_reported_but_artifacts_are_ignored(self) -> None:
        (self.repo / "notes.txt").write_text("notes\n", encoding="utf-8")
        artifact_dir = self.repo / "tmp" / "gh-prs" / "owner-repo-pr-1"
        artifact_dir.mkdir(parents=True)
        (artifact_dir / "packet.json").write_text("{}\n", encoding="utf-8")

        status = review.worktree_status(self.repo, artifact_dir)

        self.assertEqual(status["classification"], "untracked-only")
        self.assertTrue(status["requires_agent_assessment"])
        self.assertEqual([entry["path"] for entry in status["untracked"]], ["notes.txt"])

    def test_sha_mismatch_stops_without_switching(self) -> None:
        (self.repo / "second.txt").write_text("second\n", encoding="utf-8")
        git(self.repo, "add", "second.txt")
        git(self.repo, "commit", "-m", "second")
        current_head = git(self.repo, "rev-parse", "HEAD")

        with self.assertRaisesRegex(review.ReportError, "Do not switch or reset"):
            review.ensure_pr_worktree(
                "owner",
                "repo",
                1,
                self.pr(head_sha=self.head),
                self.repo / "artifacts",
                None,
                self.repo,
                "origin",
                review.worktree_status(self.repo),
            )

        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), current_head)

    def test_creates_worktree_only_when_branch_is_not_checked_out(self) -> None:
        git(self.repo, "switch", "-c", "main")
        state = review.ensure_pr_worktree(
            "owner",
            "repo",
            1,
            self.pr(),
            self.repo / "artifacts",
            None,
            self.repo,
            "origin",
            review.worktree_status(self.repo),
        )

        self.assertEqual(state["ownership"], "helper-created")
        self.assertEqual(Path(state["worktree"]), self.repo / "artifacts" / "worktree")
        self.assertEqual(git(Path(state["worktree"]), "rev-parse", "HEAD"), self.head)

    def test_packet_loader_rejects_incomplete_and_mismatched_runs(self) -> None:
        packet_path = self.repo / "approval_packet.json"
        state_path = self.repo / "run_state.json"
        packet_path.write_text(json.dumps({"generation_id": "old"}), encoding="utf-8")
        state_path.write_text(json.dumps({"generation_id": "new", "status": "in-progress"}), encoding="utf-8")

        with self.assertRaisesRegex(ValueError, "not complete"):
            printer.load_packet(packet_path)

        state_path.write_text(json.dumps({"generation_id": "new", "status": "complete"}), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "does not match"):
            printer.load_packet(packet_path)

        packet_path.write_text(json.dumps({"generation_id": "new"}), encoding="utf-8")
        self.assertEqual(printer.load_packet(packet_path)["generation_id"], "new")

    def test_cleanup_preserves_reused_worktree(self) -> None:
        review_dir = self.repo / "tmp" / "gh-prs" / "owner-repo-pr-1"
        review_dir.mkdir(parents=True)
        (review_dir / "worktree_state.json").write_text(
            json.dumps({"ownership": "reused", "worktree": str(self.repo)}),
            encoding="utf-8",
        )

        proc = subprocess.run(
            ["python3", str(SKILL_DIR / "scripts" / "cleanup_review_artifacts.py"), str(review_dir)],
            check=True,
            capture_output=True,
            text=True,
        )

        self.assertTrue(self.repo.exists())
        self.assertFalse(review_dir.exists())
        self.assertIn(f"preserved_reused_worktree={self.repo}", proc.stdout)


if __name__ == "__main__":
    unittest.main()
