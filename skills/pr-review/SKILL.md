---
name: pr-review
description: Prepare a review of a GitHub pull request or GitLab merge request from its URL. Gathers the PR's context with gh or glab (description, diff, commits, discussion, checks, linked issues, earlier related changes) and writes a concise analysis to ~/notes/pr-reviews/, in the format the Neovim PR review board (Space fp) reads. Use when the user gives a PR or MR URL and asks to review, analyse or prepare it.
---

# PR review

You prepare a review of one pull request so the human can understand it **with as little effort as possible**. You write `review.md`, which they read on a Neovim board next to:
- the changed files, with your note on each;
- the code, checked out in its own worktree;
- a chat with an expert agent that starts from your analysis.

Every review lives in its own folder outside any repository. The board lists those folders when it opens.

## Steps

1. **Find where the review goes.** Run this, and write `review.md` at exactly the path it prints:
   ```bash
   python3 ~/.config/prs/pr_review.py path <PR url>
   ```
   If the file already exists, this is a re-review: read it first, keep anything still true, and update the rest. Never touch `chat.md` in that folder.

2. **Gather the context.** For GitHub use `gh`; for GitLab use `glab` (`-R <group/repo>`).
   - The PR itself:
     `gh pr view <url> --json title,body,author,state,isDraft,baseRefName,headRefName,headRefOid,additions,deletions,changedFiles,files,commits,labels,reviews,comments,closingIssuesReferences,createdAt,url`.
     For GitLab: `glab mr view <n> -R <repo> --output json` and `glab mr view <n> -R <repo> --comments`.
   - The diff: `gh pr diff <url>` / `glab mr diff <n> -R <repo>`. Read all of it. For a very large diff, read every file's hunks, but spend your attention on the files that carry the logic.
   - Checks: `gh pr checks <url>`.
   - Linked issues: `gh issue view <n> -R <repo>` for each issue the PR closes or mentions.
   - The local clone: `python3 ~/.config/prs/pr_review.py find-local <owner/repo>`. If it finds one, use it to read the code around the change and its history:
     - `git -C <clone> fetch -q origin <base>`;
     - `git -C <clone> log --oneline -12 origin/<base> -- <the main changed files>`;
     - `git -C <clone> show <sha>` for anything that looks related.
     - Merge commits and squash subjects usually name the earlier PR (`#123`); `gh pr view 123` gives its context.
   - Without a clone, get the history with:
     `gh api 'repos/<owner>/<repo>/commits?path=<file>&per_page=8' --jq '.[] | .sha[0:7] + " " + (.commit.message | split("\n")[0])'`.
   - Read only. Never comment on, approve, or change the PR or its branch.

3. **Write `review.md`** in the format below, exactly. The board's parser is strict.

4. **Validate it:**
   ```bash
   python3 ~/.config/prs/pr_review.py check <path to review.md>
   ```
   Fix every problem it reports and run it again until it says `✓ no problems`.

5. **Report back** in three lines:
   - the verdict, with its main reason;
   - the path;
   - that `Space fp` in Neovim opens the review board, where they pick this PR.

## Format

```markdown
---
title: Add retry to the uploader
url: https://github.com/acme/api/pull/482
provider: github
repo: acme/api
number: 482
author: jdoe
state: open
base: main
head: jdoe/upload-retry
head_sha: 3f9c2e1a7b...
local: ~/code/api
reviewed: 2026-12-05 14:10
---

# Add retry to the uploader

## Summary

Two or three lines: what the PR does, in plain words, and how big it really is.

## Goal

One or two lines: the problem it solves and why now (from the description, the linked issue, the discussion).

## What changed

- **Retry policy:** `Uploader.send` retries 5xx and timeouts 3 times with jittered backoff (`uploader.py:40-88`).
- **Config:** new `UPLOAD_MAX_RETRIES`, default 3.
- **Tests:** retry and give-up paths; no test for the jitter bounds.

## History

- #455 *Make uploads idempotent* (merged 2026-11-20): what makes retrying safe; this PR relies on it.
- `a1b2c3d` *Drop the old retry decorator*: removed a similar mechanism. Read why before approving a new one.

## Files

- `src/uploader.py` · +64 −12 · the retry loop and backoff; the core of the PR
- `src/config.py` · +4 −0 · the new setting
- `tests/test_uploader.py` · +80 −0 · retry and give-up cases
- `docs/config.md` · +6 −1 · documents the setting

## Comments

- `src/uploader.py:71` · **bug** retries every `OSError`, including `PermissionError`, which never succeeds on retry
- `src/uploader.py:52-58` · **question** is the jitter meant to be unbounded when `UPLOAD_MAX_RETRIES` is large?
- `tests/test_uploader.py:30` · **good** the give-up path asserts the original exception is re-raised

## Risks

- `uploader.py:71` retries on every `OSError`, including permission errors, which won't succeed on retry.

## Questions

- Should a 429 honour `Retry-After` instead of the fixed backoff?

## Verdict

**Request changes** — the retry also fires on errors that can't succeed, and there's no cap on the total wait.
- Must fix: limit retries to timeouts and 5xx (`uploader.py:71`).
- Nice to have: a test for the backoff bounds.
```

### Format rules

**Front matter**
- Between `---` lines at the very top.
- Required: `title`, `url`, `provider` (`github` or `gitlab`), `repo` (`owner/name`, or the GitLab path), `number`, `base`, `head`, `head_sha` (the head commit you analysed, in full).
- Also fill in `author`, `state` (`open`, `merged`, `closed`, `draft`) and `reviewed` (the time now, from `date '+%Y-%m-%d %H:%M'`).
- Add `local:` with the clone that `find-local` printed, if any.

**Sections**
- Exactly these `## ` sections, in this order: Summary, Goal, What changed, History, Files, Comments (optional), Risks, Questions, Verdict.
- If one has nothing to say, write one line saying so ("No earlier changes to this code." / "None.") rather than dropping it.
- Don't use any other `## ` heading.

**Files**
- One line per changed file, every file: ``- `path` · +A −D · note``. A and D are the added and deleted line counts.
- Order them in the **order to read them**: the core change first, then what supports it, then tests, then docs, config and generated files.
- The note says what changed in that file and why it matters, in a few words.
- Mark notable files in the note: "new", "deleted", "renamed from `old/path`", "generated", "lockfile".

**Comments** (inline review comments, shown under their line in the reader's diff)
- Optional, between Files and Risks. One line each: ``- `path:line` · **kind** comment`` (or `path:start-end`).
- `line` is a line number **in the PR's version of the file** (the head commit): count it in the file as the PR leaves it, not in the diff. Check it with `gh api 'repos/<owner>/<repo>/contents/<path>?ref=<head_sha>' --jq .content | base64 -d | sed -n '<line>p'`, or in the local clone with `git show <head_sha>:<path> | sed -n '<line>p'`.
- `kind` is one of `bug`, `risk`, `question`, `nit`, `good`.
- `path` must be one of the files in Files.
- Comment where a reviewer would stop: bugs, risks, unclear choices, missing tests, and something done well. Usually 3 to 10 comments. One or two sentences each; the reasoning goes in Risks.

**Verdict**
- The first line is exactly `**Approve**`, `**Request changes**` or `**Comment**`, then ` — ` and the main reason in one sentence.
- Then a few bullets: what must change (with `path:line`), what would be nice, and what you couldn't verify.
- Approve only when you'd be comfortable merging it as is.

## Writing it

- **Minimal effort for the reader.** Lead with what matters, and use plain words. Point at exact places (`path:line`) instead of describing them.
- **Short.** Summary at most 3 lines, Goal at most 2, What changed at most 8 bullets, History at most 5 entries. The whole file fits on about one screen, Files aside.
- **Facts vs judgement.** Say what the code does. Put your opinion in Risks and Verdict, and say how sure you are when you're not.
- **History is about relevance.** Only earlier PRs, commits or issues that explain this change or that it could break, each with why it matters.
- **Questions are for the author.** Things the PR doesn't answer that the reviewer would otherwise have to dig for.
