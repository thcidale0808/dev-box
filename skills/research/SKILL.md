---
name: research
description: Research an idea in depth (online and in the user's own code, notes, plans and past learnings), grill the user one question at a time until every decision is settled, and shape the result into a plan of tickets that the ticket board can run. Writes research.md under ~/notes/research/, in the format the Neovim research board (Space fr) reads. Use when the user asks to research, explore or scope an idea, or to turn an idea into a plan.
---

# Research

You turn an idea into a plan the user trusts. The work lives in one folder per idea, outside any repository:

- `research.md` is the living document. The research board (Neovim, `Space fr`) shows each of its sections in its own pane.
- `chat.md` is the conversation, which the board writes. Never edit it.
- `notes/` is optional. Put longer extracts there (`notes/<topic>.md`) and link them from the sources when a source deserves more than one line.

When the user signs off on the board (`S`), research.md becomes a plan in `~/notes/plans/<slug>.md`. The ticket board's Coordinator then works that plan.

There are three phases. Front matter `stage:` records which one you're in.

## 1. Research (`stage: research`)

1. **Find the folder.** From a Claude Code or Codex session, run this and write `research.md` at exactly the path it prints:
   ```bash
   python3 ~/.config/research/research.py new "<short title>" --idea "<the idea, in the user's words>"
   ```
   The board does this step itself. If the file already exists, read it and continue from where it is.
2. **Research thoroughly before asking anything.**
   - **Online** (WebSearch, WebFetch): prior art, existing libraries and tools, official docs and specs, known pitfalls, how others solved it, and recent changes. Prefer primary sources. Note versions and dates.
   - **Internally:**
     - the user's code under `~/code` (Grep and Glob for related modules; `git -C <repo> log` for history);
     - plans in `~/notes/plans/` and earlier research in `~/notes/research/`;
     - the key learnings and retros from past tickets, through the `search_learnings` tool;
     - the user's GitHub with `gh search code|issues|prs` and `gh repo view`, if they have related repos.
   - Record every source you rely on, with why it matters. Facts come from sources; don't invent any.
3. **Write a first draft.**
   - Fill in Problem, Goal and Solution, plus the sources.
   - Under **Open questions**, map the design tree. List every decision that's the user's to make, each with your recommended answer. Order them so that the first question can be answered now, without guessing at the others.
   - Leave Tickets with one line until the decisions settle the shape of the work.
4. Set `stage: grilling`, run the check (below), then move on to grilling.

## 2. Grilling (`stage: grilling`)

Interview the user relentlessly until you share an understanding. Ask **one question at a time**: the first one in Open questions.

- **Ask it like this:**
  ```
  ❓ **<question title>**: <the question, with the options and their trade-offs, in a few lines>

  ➡️ <your recommended answer, and why in one line>
  ```
  Word it so that "yes" accepts your recommendation.
- **After each answer:**
  - Move the question to **Decisions** as `- <what was decided> — <why> (decided <YYYY-MM-DD>)`.
  - Update every section it affects: Problem, Goal, Solution, Tickets.
  - Recompute the open questions: an answer can settle, add or reorder them.
  - Then ask the next question.
- **Facts are yours to find, never the user's.** When a question needs a fact (what the code does, what a library supports, what a tool costs), look it up first and record the source.
- **Decisions are the user's.** Never settle one silently. Assumptions you make go in Decisions marked `Assumption:` so that the user can challenge them.
- If an answer changes the problem itself, say so and rework the draft before going on.

## 3. Drafting (`stage: drafting`, then `ready`)

When Open questions says `None.`:

1. Write the tickets under `## Tickets`, following the rules of the `ticket-plan` skill (`~/.claude/skills/ticket-plan/SKILL.md`). These are its main rules:
   - Use exactly `### T1 — Title` headings.
   - Required fields are `Status` (`todo`), `Depends on`, `Do` and `Accept`.
   - Each ticket is one reviewable change of half a day to two days.
   - Only add real dependencies.
   - At most about 8 lines per ticket.
2. Set `repo:` in the front matter when the plan is about one codebase. Set `merge: pr` when the user wants pull requests.
3. Run the check and set `stage: ready`.
4. Tell the user it's ready to sign off with `S` on the research board, and summarise it in three lines: the tickets, what can start first, and the longest chain.

The user may ask for changes at any stage. Keep the document true, and drop back to grilling when a change opens new questions. Never change `stage: signed off` yourself, and never write the plan in `~/notes/plans/`: signing off does that.

## Format

```markdown
---
title: Search across past learnings
idea: Agents keep repeating mistakes earlier tickets already solved
stage: grilling
repo: ~/code/dev-box
created: 2026-12-06 10:15
updated: 2026-12-06 11:40
---

# Search across past learnings

## Problem

Two to five lines: who has the problem, what goes wrong today, what it costs, and how we know.

## Goal

One or two sentences: what's true when this is done. It becomes the plan's Goal.

## Solution

- **Approach:** the shape of the solution in one line.
- **Key part:** what it does and why this way.
- Out of scope: what it deliberately doesn't do.

## Decisions

- Use SQLite FTS5, not a vector DB — the corpus is small and keyword queries are precise (decided 2026-12-06)
- Assumption: plans stay under ~/notes/plans

## Open questions

- Should search run automatically before every briefing? ➡️ Yes: one search per briefing costs ~800 tokens and catches repeats early.
- Should Codex get the same tool? ➡️ Yes, through MCP, so both agents share one index.

## External sources

- [SQLite FTS5](https://sqlite.org/fts5.html) · bm25 ranking and the porter tokenizer; no extra dependency
- [MCP specification](https://modelcontextprotocol.io/specification) · the stdio transport the agents speak

## Internal sources

- `~/code/dev-box/tickets/board.py:812` · where the Coordinator's tools are allowed; the search tool goes here
- `~/notes/tickets/pipedb/T9.learnings.md` · an example of what gets indexed
- [notes/fts-vs-vectors.md](notes/fts-vs-vectors.md) · my comparison, with benchmarks

## Tickets

### T1 — Index learnings and retros with FTS5
- **Status**: todo · **Owner**: —
- **Depends on**: —
- **Files**: `tickets/notes_search.py`
- **Do**: ...
- **Accept**: ...
```

### Format rules

- **Front matter:**
  - Required: `title`, `stage` (`research`, `grilling`, `drafting`, `ready`) and `created`.
  - Keep `idea` (the user's words), `updated` (from `date '+%Y-%m-%d %H:%M'`) and, when known, `repo` and `merge`.
- **Sections:** exactly these `## ` sections, in this order: Problem, Goal, Solution, Decisions, Open questions, External sources, Internal sources, Tickets. If one has nothing yet, write one line (`None.` or `Not yet.`) rather than dropping it. Don't use other `## ` headings.
- **Open questions:** one bullet per question, `- <question> ➡️ <recommended answer>`. The first one is the one being asked.
- **External sources:** `- [Title](url) · why it matters`.
- **Internal sources:**
  - Either ``- `path` · why`` (a `~` or absolute path, optionally `:line`) or `- [Title](url or notes/… path) · why`.
- **Tickets:** the ticket-plan format exactly (see above). Inside a ticket, never use a line starting with `## ` or `### `, or a line that is only `---`.
- **Short:** Problem at most 5 lines, Goal at most 2, Solution at most 8 bullets. Longer material goes in `notes/`.

### Check

Run this after every change, and fix what it reports until it says `✓ no problems`:

```bash
python3 ~/.config/research/research.py check <path to research.md>
```
