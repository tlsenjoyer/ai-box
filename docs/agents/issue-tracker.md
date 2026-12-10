# Issue tracker: GitHub

Specs and tickets live in https://github.com/tlsenjoyer/ai-box/issues. Use `gh` with `--repo tlsenjoyer/ai-box`.

- Before publishing, verify the destination with `gh repo view tlsenjoyer/ai-box --json nameWithOwner` and check for an existing issue to avoid duplicates.
- Create issues with `gh issue create --repo tlsenjoyer/ai-box --title "..." --body-file <file>`; use body files for multiline edits and comments too.
- Read with `gh issue view <number> --repo tlsenjoyer/ai-box --json number,title,body,labels,comments`.
- List with `gh issue list --repo tlsenjoyer/ai-box --state open --json number,title,labels`.
- Apply labels with `gh issue edit <number> --repo tlsenjoyer/ai-box --add-label <label>`; roles are defined in `triage-labels.md`.
- Use native GitHub sub-issues and dependencies where supported. Otherwise record `Part of #<parent>` and `Blocked by: #<number>` in ticket bodies.
- When closing an issue, post the explanation before closing it.

“Publish to the issue tracker” means create a GitHub issue. “Fetch the ticket” means read that issue and its discussion.

## Pull requests as a triage surface

PRs as a request surface: no.
