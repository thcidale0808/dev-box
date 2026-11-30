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
| `Space ft` | Ticket picker (PLAN.md): `Enter` open in plan · `Ctrl-w` switch to its worktree · `Ctrl-d` diff vs main · `Ctrl-g` lazygit there. The preview ends with the ticket's lineage |
| `Space fT` | Dependency graph, step by step, with what's ready and the longest open chain: `l` lineage of the ticket under the cursor (needs / unblocks) · `g` whole graph · `Enter` open in plan · `q` close |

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
