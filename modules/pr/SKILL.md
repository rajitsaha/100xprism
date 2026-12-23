---
name: pr
description: Create a GitHub Pull Request with full AI review. Human approves and merges.
category: lifecycle
tier: on-demand
slash_command: /pr
---

# PR — Create Pull Request with AI Review

Create a GitHub Pull Request with full AI review. Human approves and merges — do NOT merge automatically; always stop after PR creation and AI review.

## Step 0 — Smart default: ensure feature branch

```bash
PROJECT_ROOT=$(git rev-parse --show-toplevel)
cd "$PROJECT_ROOT"
DEFAULT_BRANCH=$(git symbolic-ref refs/remotes/origin/HEAD 2>/dev/null | sed 's@^refs/remotes/origin/@@')
DEFAULT_BRANCH="${DEFAULT_BRANCH:-main}"
CURRENT_BRANCH=$(git branch --show-current)
```

**If on the default branch:** Run the **branch** workflow first to create a feature branch. Then continue.

**If on a feature branch:** Continue with PR creation.

---

## Phase 1 — Pre-flight

Run the **gate** workflow. All gates must pass before creating a PR (Gates 1–3 always; Gates 4–5 when applicable).

**If any gate fails → STOP. Fix issues first. Do NOT create a PR with failing gates.**

---

## Phase 2 — Push branch

```bash
git push -u origin "$CURRENT_BRANCH"
```

---

## Phase 3 — Generate PR content

### Title
- Derive from branch name and commit messages
- Under 70 characters
- Use conventional format: `feat: add user authentication`

### Body
Generate from the diff against the default branch:

```bash
git log "$DEFAULT_BRANCH"..HEAD --oneline
git diff "$DEFAULT_BRANCH"...HEAD --stat
```

Structure the body as:

```markdown
## Summary
- [2-3 bullet points describing what changed and why]

## Changes
- [list of key files/areas modified]

## Test plan
- [ ] [How this was tested]
- [ ] [What to verify during review]

## Related issues
[Auto-detected from commit messages: "fixes #42", "closes #13", etc.]
```

---

## Phase 4 — Create PR

```bash
gh pr create \
  --title "<generated title>" \
  --body "<generated body>" \
  --base "$DEFAULT_BRANCH" \
  --head "$CURRENT_BRANCH"
```

Capture the PR number and URL from the output.

---

## Phase 5 — AI Review

Review the PR once, with your tool's own review, and post the findings on it: `/code-review <PR_NUMBER> --comment` in Claude Code, `codex review --base "$DEFAULT_BRANCH"` in Codex. If it has none, read `git diff "$DEFAULT_BRANCH"...HEAD` yourself.

Also check what a general review cannot know:

- The diff does what the title and description say, and nothing they leave out.
- New behaviour has a test that would fail without it.
- Breaking changes to APIs, schemas, config or defaults are called out in the description.

If the review did not post itself, post it, with a file and line for each finding and what must be fixed before merge first:

```bash
gh pr comment <PR_NUMBER> --body "<findings, or: No issues found.>"
```

---

## Phase 6 — Stop (Human-in-the-Loop)

**DO NOT MERGE.** Print the PR summary and stop — merge is the human's responsibility.

```
PULL REQUEST CREATED
PR:      #<number> — <title>
Branch:  <branch> → <default_branch>
Review:  AI review posted ✅ | Gate: ✅ all passed
URL:     <pr_url>
STATUS:  Awaiting human approval. DO NOT auto-merge.
```
