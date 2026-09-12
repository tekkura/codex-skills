# gh-prs Workflow

Use this skill when you want Codex to create, review, update, or repair a GitHub pull request through `gh`.

## User Interface

Common requests:

```text
Please review https://github.com/OWNER/REPO/pull/123
Address the remaining review feedback on PR 123
Create a PR for the current branch
Update the PR body
Mark this PR ready for review
Merge PR 123
cleanup
check again
```

For GitHub writes, Codex should first show the exact intended action and ask for approval. Approval to review is not approval to edit, push, comment, merge, or rerun checks.

## Existing PR Review Workflow

When asked to review an existing PR, Codex should:

1. Run `review_pr_for_approval.py` from the target repository checkout.
2. Validate `approval_packet.json` with the packet printer, then read `approval_packet.md`, `pr.diff`, repository review policy, and current-session review prompt.
3. Inspect the exact PR head checkout selected by the helper. An existing registered checkout is reused; otherwise the helper creates one.
4. Return an approval packet to the user before any writes.
5. After approval, make approved repo edits if needed.
6. Commit approved edits directly in the prepared PR head-branch worktree.
7. Push to the PR head branch with the packet-provided push command.
8. Post approved inline replies and linked top-level responses for every unresolved target in the packet.
9. Stop and offer `check again` or `cleanup`.

Important behavior:

- Unresolved inline thread presence is enough to require a draft inline response.
- Each reviewer's latest decision-bearing `CHANGES_REQUESTED` review requires assessment of its complete body and a draft linked top-level response. Later `APPROVED`, `CHANGES_REQUESTED`, or `DISMISSED` decisions supersede older ones; `COMMENTED` reviews do not.
- Prior comments on a thread do not remove the need for an approved inline response.
- `Proposed commits: None` does not imply `Draft inline response: None`.
- `#codex-reply` is only for Codex/GitHub Actions authored review comments. Human reviewer threads get normal inline replies.
- The skill does not wait for `codex-reply` workflow verdicts and does not resolve threads.
- Historical and informational review summaries remain context only; approved latest review-level change requests receive linked top-level responses.
- Each refresh is staged under a generation ID and published only when complete. A failed run invalidates the current packet; do not use residual artifacts or construct a manual review checkout.
- Tracked dirt or a head-SHA mismatch blocks reuse. Untracked dirt is reported for relevance assessment and is never cleaned automatically.

## Check Again And Cleanup

After a completed review pass:

- `check again` reruns `review_pr_for_approval.py` for the same PR and produces a refreshed approval report.
- `cleanup` runs `cleanup_review_artifacts.py` to remove the helper-created review worktree and artifacts.

Cleanup removes only helper-created worktrees. Reused user-owned worktrees are preserved, and no dirty checkout is cleaned automatically.

## Dependencies

- `python3`
- `git`
- `gh` authenticated with the correct project token
- Existing target-repository remote for the PR repository
- SSH access when pushing over SSH

The Python helpers use only the standard library.
