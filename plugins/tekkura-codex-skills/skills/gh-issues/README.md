# gh-issues Workflow

Use this skill when you want Codex to create, edit, triage, comment on, or manage GitHub issues through `gh`.

## User Interface

Common requests:

```text
Create an issue for this bug
Open an issue in OWNER/REPO for the missing validation
Add a comment to issue 42
Label issue 42 as bug
Set the milestone on issue 42
Triage the open issues
```

For GitHub writes, Codex should first show the exact repository, issue target, body or metadata changes, and ask for approval.

## Expected Workflow

For issue creation or edits, Codex should:

1. Determine the target repository with `gh repo view --json owner,name` unless the user supplied `OWNER/REPO`.
2. Discover available labels, milestones, assignees, issue types, or project fields when the request depends on them.
3. Infer conservative defaults only when they are clear.
4. Ask before publishing or editing anything on GitHub.
5. Use first-class `gh issue` commands where possible.
6. Use `gh api` only for metadata or project features not exposed by `gh issue`.
7. Report the final issue URL and any metadata set.

## Defaults

- Labels, assignees, milestones, projects, and issue type default to none unless the user requested them or repository conventions make them clear.
- Nontrivial bodies and comments should be written to a temporary file and passed with `--body-file`.
- Placeholder metadata should not be published just to avoid asking a question.

## Dependencies

- `gh` authenticated with the correct project token
- Repository access for the requested issue operation

No Python package dependencies are required for this skill.
