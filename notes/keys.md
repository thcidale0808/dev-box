# Keys cheat sheet

In Neovim, `Space` is the leader key.

## Neovim: files and windows

| Keys | Action |
|---|---|
| `Space t` | Open/close the file tree |
| `Ctrl-w h` / `Ctrl-w l` | Move to the left (tree) / right (file) window |
| `v` (in tree) | Open the file in a side-by-side split |
| `Space ff` / `Space fg` / `Space fb` | Find a file / search text / list open files |
| `Ctrl-u` / `Ctrl-d` | Scroll half a page up / down |
| `:q` / `:wq` / `:bd` | Close the split / save and close / close the file |
| `Space m` | Toggle Markdown formatting |
| `Space ft` | Ticket board: pick a plan from `~/notes/plans/`, then its tickets, dependency graph, codex's analysis and a chat (see below) |
| `Space fT` | Dependency graph, step by step, with what's ready and the longest open chain: `l` lineage of the ticket under the cursor (needs / unblocks) · `g` whole graph · `Enter` open in plan · `q` close |

## Ticket board (`Space ft`)

First pick a plan: the Markdown plans in `~/notes/plans/`, written by the `ticket-plan` skill (ask Claude Code or Codex to plan the work). A plan with `repo:` at the top is tied to that code: the analysis reads it and git branches show what's in progress. Without it, states come from each ticket's `Status`. No plans means no board.

Left: every ticket, with its state, `⚙` if it has a task agent (`!` when that agent needs you) and the analysed complexity (`S` `M` `L` `XL`). Moving the cursor shows that ticket: its text, codex's analysis (summary, work, complexity, risks, refinement questions scored 5 = blocks the work … 1 = nice to know) and its dependency graph (what it needs ← ticket → what it unblocks). The analysis starts by itself when you stay on an open ticket without one; it only reads code.

Two kinds of agents:

- **Coordinator** (right column, always visible): Claude Code, one per plan, and the technical lead. It knows the plan, records your decisions in it, briefs task agents and unblocks them. It never implements: it can read code, run the project's checks and edit the plan. Answer the analysis's refinement questions here.
- **Merging:** tell the Coordinator to merge a ticket. It checks first: fast-forward, a clean worktree, no open `REVIEW:` comments, Accept covered by tests, checks passing, scope. Then it fast-forwards `main` and marks the ticket done, or tells you exactly what blocks the merge and gets the task agent to fix it. It never merges without your go-ahead.
- **Cleaning up:** after a merge, tell the Coordinator to clean up the ticket. It closes the task agent's herdr tab, removes the worktree and the local branch, and drops the agent's Codex profile. It refuses, and says why, if the branch isn't in `main`, the worktree has uncommitted or untracked files, or the agent is still working. Nothing is forced. Pushing `main` and deleting remote branches stay with you.
- **Pull requests:** ask the Coordinator for one. It pushes only that ticket's branch (never `main`, never forced), opens the PR with `gh`, and gives you the URL.
- **Task agent** (bottom, only for a ticket that has one): Codex in the ticket's worktree, in its own herdr tab, responsible for implementing it. `s` starts it, or ask the Coordinator to hand the ticket over: the Coordinator writes the briefing (or asks you first if a high-importance question is open), then the board creates the worktree and branch, starts Codex and sends it the briefing.
- **Approvals:** when a task agent stops at a prompt (a commit, a command outside its sandbox), the Coordinator handles it. It re-reads the repo's rules, checks the diff against the ticket's Accept list, runs the tests, then approves or denies with a correction. It never approves anything touching main, pushes or merges: those come to you, and the list shows `!`. Answer it in its chat, and it approves or denies from there.
- They talk through the board. A task agent's `@coordinator: …` line goes to the Coordinator, and the Coordinator's `→ T8: …` lines go to that task agent. After two hops it's over to you, so they can't loop.

- **Key learnings:** when a ticket worked on through the board becomes done, the Coordinator writes its key learnings (technical, business and product, next time) to `<ID>.learnings.md`. `K` opens them, or writes them if there aren't any yet.
- **Retro:** `R` has the Coordinator ask each running task agent for a short retro, read the tickets' conversations and learnings, and write `retro-<date>.md`: what went well, what didn't, each agent's view, the numbers, and actions with an owner. The next retro covers only what happened since.
- **Past learnings feed back in:** every briefing request comes with a search of earlier learnings and retros (all plans), and the Coordinator carries into the briefing only what applies. Both agents also have a `search_learnings` tool: the Coordinator searches before approvals and merges, a task agent when it's stuck. You can use it too: `python3 ~/.config/tickets/notes_search.py search "<terms>"`.

Chats and analyses are kept in `~/notes/tickets/<plan>/`, and each briefing in `<ID>.brief.md` there. The task agent is given only that path, and is told to re-read it when `b` updates it. Task agents need Neovim running inside herdr, and a plan with `repo:`.

| Keys | Action |
|---|---|
| `Tab` / `Shift-Tab` | Next / previous pane |
| `c` | Message the Coordinator (`Enter` sends, `Esc` back to the list) |
| `s` | Start the ticket's task agent, or show its herdr tab if it has one |
| `i` | Message the ticket's task agent |
| `b` | Ask the Coordinator for a new briefing (sent to the running agent as an update) |
| `f` | Refine the ticket: the Coordinator asks its open questions one at a time (with a recommendation; answer `yes` or your own), and records each answer in the ticket's Notes |
| `a` | Analyse the ticket (again) |
| `+` / `-` | More / fewer upstream levels in the graph |
| `w` | Whole plan graph / back to this ticket |
| `Enter` | In the list: open in the plan · in the graph: select the ticket under the cursor |
| `o` / `D` / `L` | Open in the plan / diff its branch vs main / lazygit in its worktree |
| `r` | Reload |
| `p` | Switch to another plan |
| `K` | The ticket's key learnings: open them, or have the Coordinator write them |
| `R` | Run a retro with the agents (saved as `retro-<date>.md`) |
| `C` | Hand the Coordinator over to a fresh session: the old one writes a handoff note, and the new one catches up from it, the plan and the old conversation (all kept in `~/notes/tickets/<plan>/`) |
| `q` | Close |

## Research board (`Space fr`)

First pick a research from `~/notes/research/`, or `＋ New research…`. Top: the title and the stages (research › grilling › drafting › ready › signed off). Left: problem and goal, solution, sources. Middle: the tasks and the selected task. Right: the question being asked (with what's next and what's decided), and the chat with the researcher.

| Keys | Action |
|---|---|
| `y` | Yes: accept the recommended answer to the current question |
| `c` | Message the researcher (`Enter` sends, `Esc` back) |
| `a` | Ask about what's under the cursor: a task, source, question, decision or solution line |
| `R` | Research something further |
| `D` | Draft (or redo) the tasks now |
| `S` | Sign off: write the plan to `~/notes/plans/` |
| `T` | Open the signed-off plan on the ticket board |
| `Enter` | Open a source (browser, or the file at its line) / go to a task's details |
| `z` | Zoom the current pane (`z` / `q` back) |
| `1`–`7` / `Tab` | Jump to a pane / next pane |
| `e` / `N` | Edit `research.md` / browse the researcher's notes |
| `r` / `p` / `?` / `q` | Reload / switch research / keys / close |

## Data board (`Space fd`)

Pick an investigation from `~/notes/data/`, start one with your question, or add a ClickHouse connection (the first time it asks for one; saved in `~/.config/data-board/connections.toml`). Left: question, answer, findings, hypotheses; the schema. Middle: the queries; the selected one's result, with a text chart above the table. Right: the analyst.

| Keys | Action |
|---|---|
| `Enter` | On a finding or hypothesis: show its query · on a query: its result |
| `c` / `a` / `w` | Message the analyst / ask about what's under the cursor / why? (the evidence for a finding) |
| `n` / `N` | Write a query yourself / start from the selected one: `:w` runs it (read-only) and adds it as the next `Q`, marked ◆ (`q` closes without running) |
| `e` / `R` | Edit the query (`:w` saves and reruns it in place; you're told which findings cite it) / run it again (also approves a held-back big scan) |
| `S` | Show all of the query's SQL |

In the query editor (`n`, `N`, `e`): a table browser on the left: `Enter` / `l` expands a table into its columns (with types), `Enter` on a column inserts it at the cursor, `i` inserts a table's name, `h` collapses, `Tab` switches between the browser and the SQL. Table and column names also complete as you type. `:w` runs, `q` closes.
| `v` / `C` | Chart in the browser / next text chart (auto, bars, lines, none) |
| `s` / `K` / `E` | Refresh the schema / the database's knowledge file / edit investigation.md |
| `x` | Export as a notebook (opens it; `Space ri` starts the kernel) |
| `z` / `1`–`5` / `Tab` | Zoom / jump to a pane / next pane |
| `p` / `r` / `?` / `q` | Another investigation / reload / keys / close |

## Notebooks (`.ipynb`)

| Keys | Action |
|---|---|
| `Space ri` / `Space rk` | Start the notebook's kernel / pick another |
| `Space rr` | Run the cell (in visual mode: the selection) |
| `Space rn` / `Space ra` / `Space rl` | Run the cell and go to the next / run all / run the line |
| `]]` / `[[` / `Space rc` | Next / previous cell / new cell below |
| `Space ro` / `Space rh` / `Space rd` | Open the cell's output / hide output / delete it |
| `Space rp` | Open the plot in a viewer |
| `Space rx` / `Space rR` | Interrupt / restart the kernel |
| `Space rN` / `Space rI` | New notebook / can this terminal show images? |

## PR review board (`Space fp`)

First pick a review: the folders in `~/notes/pr-reviews/`, written by the `pr-review` skill (give Claude Code or Codex a PR URL and ask for a review). No reviews means no board.

Left: the changed files in the order to read them, with `+added −deleted` and `◆n` inline comments, and under the list the note and the comments on the file under the cursor. Middle: the analysis (summary, goal, what changed, history, risks, questions for the author). Right: the verdict, and a chat with the PR expert (Claude Code). It has read the analysis, can read the PR and the code, and can update `review.md`. It never runs the PR's code and never posts anything.

The PR is checked out in its own worktree, `<clone>-reviews/pr-<n>`, detached at the PR's head; your checkout is never touched. Everything else stays in the review's folder: `review.md` and `chat.md`.

| Keys | Action |
|---|---|
| `Enter` | Open the file under the cursor, read-only, at its first comment (`q` comes back) |
| `D` | Diff the whole PR against its base, at that file (Diffview; `Space gq` closes it). The expert's comments show under their lines: bug, risk, question, nit, good |
| `g` | Check the PR out, or update its worktree to the PR's latest commit |
| `c` | Message the expert (`Enter` sends, `Esc` back to the files) |
| `u` | New commits on the PR? Update the worktree and have the expert update the analysis |
| `V` | Ask the expert to reassess the verdict |
| `m` | Open one of the selected file's comments, with its thread |
| `S` | Comments to post: mark them, then post the marked ones as one review |
| `?` | All the keys |
| `o` / `e` / `L` | Open the PR in the browser / edit `review.md` / lazygit in the review worktree |
| `Tab` / `Shift-Tab` | Next / previous pane |
| `r` / `p` / `q` | Reload / switch review / close |

In the diff (`D`) and in opened files (`Enter`):

| Keys | Action |
|---|---|
| `]m` / `[m` | Next / previous review comment (opens its thread at the bottom; the thread follows the cursor) |
| `c` | Discuss the comment at the cursor in its thread |
| `a` | Ask the expert about the line at the cursor; it adds a comment there if it deserves one |
| `q` | Close the thread, then back to the board (closes the diff) |

In a comment's thread (bottom panel): `i` or `Enter` reply (`Enter` sends, `Esc` back to the code, `Tab` between thread and input) · `x` drop / reopen it · `S` comments to post · `q` close.

Posting (`S` anywhere): a list of every comment with its status: `[x]` marked to post, `[ ]` not marked, `[-]` dropped, `[✓]` posted. `Space` marks / unmarks, `a` all, `n` none; the full text of the comment under the cursor shows below. `Enter` on the `[ Post N marked comments ]` button (or `P`) confirms and posts them as one review on the PR: only the inline comments, no summary comment (one notification for the author); the link is copied. Marks are saved, so you can mark as you go. The expert can reword the comment as you agree; each thread is kept in `threads/<file>-<line>.md` in the review's folder, with its status (open, dropped, posted) and link.
| `?` / `g?` | These keys / Diffview's own keys |

## Neovim: Python formatting (ruff)

| Keys | Action |
|---|---|
| (save) | Sorts imports and formats the file automatically |
| `Space cf` | Format the file without saving |
| `:FormatToggle` | Turn format-on-save off / on |
| `:ConformInfo` | Show which formatter runs for this file |

## Neovim: git

| Keys | Action |
|---|---|
| `Space gg` | Open lazygit |
| `Space gw` / `Space gW` | Switch / create a worktree |
| `Space gb` | Switch branch |
| `Space gd` / `Space gq` | Open / close the diff of uncommitted changes |
| `:DiffviewOpen main...HEAD` | Diff the whole branch against `main` (like a PR) |
| `Space gh` / `Space gf` | Commit history of the repo / of the current file |
| `]h` / `[h` | Next / previous change in the file |
| `Space hp` / `Space hr` / `Space hb` | Preview / undo a change / show who changed the line |

## lazygit

| Keys | Action |
|---|---|
| `2` / `3` / `4` | Files (uncommitted changes) / Branches / Commits |
| `[` / `]` | Switch tabs within a panel (Worktrees is in panel `2`) |
| `j` / `k`, `Enter` | Move, open (e.g. a commit's files) |
| `Space` | Stage a file / switch branch / switch worktree |
| `c` | Commit |
| `\|` (from the diff) | Full **new** version of the file; `\` goes back to the diff |
| `\` (from the diff) | Full **original** version of the file; `\|` goes back to the diff |
| `\|` `\|` | Side-by-side diff (cycle order: diff → new → side-by-side → original → diff) |
| `+` / `_` | Enlarge / shrink the diff panel (handy for side-by-side) |
| `I` | Ticket popup for this branch / commit (`Refs:`); a picker if none detected |
| `?` | All keys for the current panel |
| `q` | Quit |

## lazygit: Review menu (`X` on a file, a folder, or inside the diff)

| Keys | Action |
|---|---|
| `X` → `c` | Comment on a changed line |
| `X` → `t` | Ask the worktree's agent about a line; its reply pops up (waits if it's busy) |
| `X` → `T` | Review chat in Neovim: the file on top, the agent below (see next table) |
| `X` → `g` | General comment, added to `REVIEW.md` |
| `X` → `h` | This ticket's review log (all questions, answers and comments) |
| `X` → `i` | This ticket's description from `PLAN.md`, with its lineage, in a read-only popup (same as `I`) |
| `X` → `l` | List open comments (all worktrees) |
| `X` → `r` | Resolve (delete) a comment (all worktrees) |

## Review chat (`X` → `T`)

Opens on the file you're on, at the commit's version, with changed lines marked. Like a GitHub review, every line has its own thread: the middle pane shows the thread of the line under the cursor, and a question goes to that line's thread. Lines with a thread are marked `●`; threads include past sessions, `X` → `t` answers and `REVIEW:` comments.

| Keys | Action |
|---|---|
| `Tab` | Switch between the code and the input |
| `]h` / `[h` | Next / previous change |
| `c` | Leave a `REVIEW:` comment on the cursor line |
| `]t` / `[t` | Next / previous line with a thread |
| `R` | Show the latest version in the worktree. Happens by itself whenever the agent edits or commits the file: **bright yellow** = the latest change, dim yellow = earlier changes since the reviewed commit |
| `L` | Open the ticket's review log (`q` comes back) |
| `Enter` | Send (in the input) |
| `q` | Back to lazygit (in the input: `Esc` first) |

Every question, answer and comment is saved to `~/notes/reviews/<repo>/<ticket>.md` (e.g. `pipedb/T5-system-tables.md`), outside the repo.

Comments on a commit's files go into the worktree that has that commit checked out, so you can review a branch from `main` without switching.

## Reviewing an agent's worktree

1. `Space gw`: switch to the worktree.
2. `:DiffviewOpen main...HEAD`: read all the branch's changes. `Space gq` closes it.
3. `Space gg` → `4` → `Enter` on the commit → `X` `c`: leave comments. `|` / `\` show the full new / original file.
4. Ask the agent to address the `REVIEW:` comments.
5. `Space gw`: switch back to the main folder.

## herdr

| Keys | Action |
|---|---|
| Mouse wheel / `Fn+↑` `Fn+↓` | Scroll the pane |
| `Ctrl-b [` … `q` | Enter / leave scroll mode |
