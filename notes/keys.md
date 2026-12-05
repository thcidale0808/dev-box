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

Left: every ticket, with its state and the analysed complexity (`S` `M` `L` `XL`). Moving the cursor shows that ticket on the right: its text, codex's analysis (summary, work, complexity, risks, and refinement questions scored 5 = blocks the work … 1 = nice to know), its dependency graph (what it needs ← ticket → what it unblocks) and a chat with codex about it. The analysis starts by itself when you stay on an open ticket without one; codex only reads the code, it never changes files. The chat continues the analysis session, and `a` re-runs the analysis taking the chat's decisions into account. Kept in `~/notes/tickets/<plan>/`.

| Keys | Action |
|---|---|
| `Tab` / `Shift-Tab` | Next / previous pane |
| `i` | Ask codex about the ticket (`Enter` sends, `Esc` back to the list) |
| `a` | Analyse the ticket (again) |
| `+` / `-` | More / fewer upstream levels in the graph |
| `w` | Whole plan graph / back to this ticket |
| `Enter` | In the list: open in `PLAN.md` · in the graph: select the ticket under the cursor |
| `o` / `D` / `L` | Open in `PLAN.md` / diff its branch vs main / lazygit in its worktree |
| `r` | Reload tickets |
| `p` | Switch to another plan |
| `q` | Close |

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
