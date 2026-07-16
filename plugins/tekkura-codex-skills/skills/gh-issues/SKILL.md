---
name: gh-issues
description: Manage GitHub issues through the gh CLI. Use when creating, editing, triaging, commenting on, labeling, assigning, adding issue types, setting milestones, or updating project/project-field metadata for GitHub issues, especially when the user omits issue parameters that must be inferred and confirmed before writes.
---

# GitHub Issues

## Core Rules

- Use `gh` as the only GitHub interface.
- This includes `gh api` when first-class `gh issue` commands do not expose the needed data.
- Do not use GitHub connector tools, browser sessions, direct HTTP clients, or alternate credentials unless the user explicitly overrides this.
- For every GitHub write command, pass `--repo owner/repo` explicitly.
- Ask for approval before every GitHub write operation.
- Prefer read-only `gh` discovery before asking the user questions.
- If `gh` fails due to auth or token scope, stop. Tell the user to exit the session, source the correct project fine-grained token, and resume. Do not try broader credentials.
- Remind the user that tokens are stored in `~/.config/github-tokens/` and configured in GitHub Settings -> Developer settings -> Fine-grained tokens.

## Discovery

Before creating or modifying an issue, determine the repository with `gh repo view --json owner,name` unless the user supplied `owner/repo`.

For metadata requests, inspect available values before asking:

- Labels: `gh label list --repo owner/repo`
- Milestones: `gh api repos/owner/repo/milestones`
- Assignees/collaborators: `gh api repos/owner/repo/collaborators`
- Issue types and projects: use `gh api graphql` through `gh` when needed.

## Defaults And Confirmation

When the user omits fields, infer conservative defaults and confirm before writing.

- Title: infer from the request; ask if no concise title is clear.
- Body: draft a concise issue body with summary, expected behavior or task, and relevant context.
- Labels: default to none unless the repo has an obvious matching label.
- Assignee: default to none unless the user clearly names a person or the repo convention is discoverable.
- Type: default to none unless the requested work clearly maps to an available issue type.
- Milestone: default to none unless the user names one or there is a discoverable active milestone that clearly matches.
- Project: default to none unless the user names one or repo conventions make one clearly applicable.
- Project fields: set only values explicitly supplied or strongly implied by repo conventions; ask when unclear.

Confirmation must include the exact repository, title/body summary, labels, assignees, type, milestone, project, and project fields that will be used.

## Writing Issues

- Use `gh issue create`, `gh issue edit`, and `gh issue comment` for standard operations.
- Use `gh api` only for GitHub features not exposed by first-class `gh issue` flags, such as some project fields or issue types.
- For nontrivial bodies or comments, write the content to a temp file and use `--body-file`.
- Do not publish placeholder metadata just to avoid asking. Ask instead.
- After a successful write, report the issue URL and the metadata that was set.

## Failure Handling

- Auth or permission failure: stop and request the correct fine-grained token workflow.
- Missing metadata value: show discovered options and ask for the specific missing selection.
- Unsupported repo feature: explain the missing feature and continue with the supported subset only after approval.
