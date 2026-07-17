# GitHub access through `gh api`

Use these patterns only through `gh`. `gh api` is the expected path for PR thread state, project fields, and GitHub data that first-class `gh pr` or `gh issue` commands do not expose. Do not use GitHub connectors, browser sessions, direct HTTP clients, app-token helpers, or alternate credentials unless the user explicitly overrides the global policy.

## Build the existing-PR approval review

Run the bundled canonical helper by absolute path so it is never confused with target-repo files:

```bash
python3 <gh-prs-skill-dir>/scripts/review_pr_for_approval.py "$PR_URL"
```

Run this helper from the target repository checkout. It uses the current `gh` authentication, verifies the checkout has an existing remote for the PR repository, ensures the exact base/head commit objects are available, creates or reuses a linked PR worktree through `multi-agent-worktrees/scripts/prepare_worktree.py`, verifies the local diff against the fetched PR diff, builds the workflow-equivalent review prompt for the current Codex session, and writes a compact approval packet plus verbose debugging reports. If commit objects are missing, it may perform one targeted fetch from the matching remote; it does not clone, prune, add remotes, rewrite remote URLs, run a nested `codex review`, edit target files, commit, push, comment, resolve threads, change PR metadata, merge, close, or rerun checks.

Do not preflight this path with source-checkout `git status`. Unrelated source-checkout dirt does not block read-only PR review preparation because the helper uses a separate linked PR worktree and validates that worktree directly.

Read these first:

- `approval_packet.md`: concise PR state, unresolved-thread excerpts, current-session review prompt path, proposed commit groups, actionable top-level responses, non-actionable targets, check groups, and write categories that require later approval.
- `approval_packet.json`: compact structured fields for automation and final response generation.

Use the packet printer instead of repeated `jq` calls, ad hoc Python JSON parsing, or raw packet dumps. It prints the normal approval-prompt details, including unresolved-thread comments, current/base excerpts, draft inline replies, proposed commit validation, actionable top-level responses, and skipped non-actionable targets:

```bash
python3 <gh-prs-skill-dir>/scripts/print_approval_packet.py tmp/gh-prs/<owner>-<repo>-pr-<number>/approval_packet.json
```

Use `review_report.md` and `review_report.json` only as verbose debugging artifacts.

Use raw files under the helper's context artifacts, such as `review_threads.json`, `review_comments.json`, and `reviews.json`, only when the packet is ambiguous or an exact field is missing.

If it fails due to auth or token scope, stop and tell the user to exit the session, source the correct project fine-grained token, and resume.

If it fails because GitHub fetch or worktree preparation hit sandbox, network, or permission restrictions, retry the same helper command once with escalated execution. Do not hand-build an alternate `codex review` command.

## Fetch PR context only

Use the lower-level context helper only for debugging the canonical review helper:

```bash
python3 <gh-prs-skill-dir>/scripts/fetch_pr_context.py "$PR_URL"
```

It writes PR metadata, reviews, inline comments, unresolved review threads, issue comments, diff, detected `codex-review` items, normalized review summaries, and a manifest.

## Thread state

Fetch unresolved review threads with GraphQL; REST review comments alone do not tell whether a discussion is resolved:

```bash
gh api graphql \
  -F owner="$OWNER" \
  -F repo="$REPO" \
  -F number="$NUMBER" \
  -f query='
    query($owner: String!, $repo: String!, $number: Int!) {
      repository(owner: $owner, name: $repo) {
        pullRequest(number: $number) {
          reviewThreads(first: 100) {
            nodes {
              id
              isResolved
              comments(first: 100) {
                nodes {
                  databaseId
                  body
                  path
                  line
                  originalLine
                  url
                  author { login }
                }
              }
            }
          }
        }
      }
    }'
```

## Safe branch workflow

Never push directly to the PR head branch when fixing review feedback unless the user explicitly asks for that exact branch update.

```bash
PR_HEAD_BRANCH="$(gh pr view "$PR_URL" --json headRefName -q .headRefName)"
FIX_BRANCH="codex-fixes/${PR_HEAD_BRANCH}"
gh pr checkout "$PR_URL"
git switch "$PR_HEAD_BRANCH"
git pull --ff-only
git switch -C "$FIX_BRANCH"
git push -u origin "$FIX_BRANCH"
```

If the branch already exists remotely, fetch and reuse it when it is clearly tied to the same PR:

```bash
git fetch origin "$FIX_BRANCH":"$FIX_BRANCH" || true
git switch "$FIX_BRANCH"
```

Commit repo fixes on `"$FIX_BRANCH"` and reference the commit hash in the `#codex-reply`.

## Reply to an inline review comment

GitHub supports threaded replies for PR review comments by creating a new PR review comment that points at the existing comment id:

```bash
gh api \
  "repos/$OWNER/$REPO/pulls/$NUMBER/comments" \
  -f body="$BODY" \
  -F in_reply_to="$COMMENT_ID"
```

Use this for `#codex-reply` responses tied to inline review comments. For code fixes, the body must start with:

```text
#codex-reply
Fixed in <commit-hash>
```

Do not use a top-level issue comment for inline review-thread fixes.

After posting `#codex-reply`, poll the same review thread until a follow-up reply appears with one of:

```text
Codex follow-up verdict: **AGREE**
Codex follow-up verdict: **DISAGREE**
Codex follow-up verdict: **NEEDS_INFO**
```

If the verdict is `AGREE`, resolve the review thread with GraphQL:

```bash
gh api graphql \
  -F threadId="$THREAD_ID" \
  -f query='
    mutation($threadId: ID!) {
      resolveReviewThread(input: {threadId: $threadId}) {
        thread {
          id
          isResolved
        }
      }
    }'
```

If the verdict is `DISAGREE` or `NEEDS_INFO`, make another fix, push it, and post another in-thread `#codex-reply` with the new commit hash. Stop and ask the user after more than two non-`AGREE` cycles for the same thread.

## Add a top-level PR comment

Use this for comments that are not tied to an inline review thread, including replies to top-level issue comments or review summaries:

```bash
gh api \
  "repos/$OWNER/$REPO/issues/$NUMBER/comments" \
  -f body="$BODY"
```

If answering a top-level comment, include the original comment URL in the reply body because the API does not support true threaded replies for issue comments.

After fixing a `codex-review` review-summary finding, post an explanatory top-level comment that links the review summary and names the fixing commit. Do not post `#codex-review` by default; it triggers the issue-comment workflow path and does not satisfy cancelled or missing `pull_request_target` required checks.

## Inspect PR checks and review state

Use this to distinguish stale review decision, unresolved threads, and cancelled/failing checks:

```bash
gh pr view "$NUMBER" \
  --repo "$OWNER/$REPO" \
  --json reviewDecision,statusCheckRollup,headRefOid,url
```

Find recent workflow runs for the PR branch/head:

```bash
gh run list \
  --repo "$OWNER/$REPO" \
  --workflow "Codex PR Review" \
  --branch "$PR_HEAD_BRANCH" \
  --limit 10
```

Prefer rerunning cancelled or failed required check runs:

```bash
gh run rerun "$RUN_ID" --repo "$OWNER/$REPO"
```

If rerun is unavailable or does not create the required `pull_request_target` contexts, ask before using a no-op commit, amend, or other new push to trigger fresh required checks.

## Update the PR description

Prefer `gh pr edit --body-file` when it works:

```bash
gh pr edit "$NUMBER" --repo "$OWNER/$REPO" --body-file "$BODY_FILE"
```

If `gh pr edit` fails with a Projects Classic `projectCards` deprecation error, check `gh --version`. If `gh` is older than `2.82.1`, stop and tell the user to upgrade `gh`; do not automatically fall back to `gh api`.
