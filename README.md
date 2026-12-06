# dev-box

My macOS dev setup: Neovim, lazygit with a code-review workflow for AI agents, an agentic research board that turns ideas into plans, an agentic data board for ClickHouse, notebooks in Neovim, an agentic ticket board, an agentic PR review board, and the terminal tools around them.

## Install on a new Mac

```bash
git clone https://github.com/thcidale0808/dev-box.git ~/code/dev-box
cd ~/code/dev-box
./install.sh
```

The installer:

1. Installs Homebrew if it's missing, then everything in the [`Brewfile`](Brewfile).
2. Links the configs from this repo into place (table below). Anything it would replace is kept as `<name>.pre-dotfiles-<time>`.
3. Writes lazygit's config, filling in your home folder.
4. Registers the `notes-search` MCP server in Claude Code and Codex (if they're installed).
5. Builds bat's theme cache, creates the Python debugger venv and installs the Neovim plugins at the versions in `nvim/lazy-lock.json`.

Running it again is safe. Use `./install.sh --no-brew` to skip Homebrew.

### Then, by hand

- **Claude Code**: install it and log in (`claude`). It's the board's Coordinator.
- **Codex**: run `codex` once and log in. The review chat talks to the Codex agent running in each worktree.
- **Workspaces**: to switch Spaces with `Ctrl 1…9`, create the Spaces (`Ctrl ↑`, then `+`), then tick *Switch to Desktop N* in System Settings → Keyboard → Keyboard Shortcuts… → Mission Control.

## What's where

| In this repo | Installed at | What it is |
|---|---|---|
| `nvim/` | `~/.config/nvim` | Neovim: plugins, keys, the review chat (`lua/review_chat.lua`) and the ticket board (`lua/ticket_board.lua`, `Space ft`) and graph (`lua/tickets.lua`) |
| `lazygit/config.yml` | `~/Library/Application Support/lazygit/config.yml` (written, not linked) | lazygit: delta diffs, full-file views, the `X` review menu, `I` tickets |
| `lazygit-review/` | `~/.config/lazygit-review` | `review.py` (review comments, asking the agent, review chat backend, review log) and `version-view.py` (full-file views) |
| `tickets/` | `~/.config/tickets` | `tickets.py`: reads `docs/PLAN.md` plus git state for the ticket popup and graph · `board.py`: the ticket board's backend (graph drawing, Codex analysis and chat) · `notes_search.py`: full-text search over past learnings and retros, also an MCP server (`notes-search`) registered in Claude Code and Codex |
| `delta/`, `bat/` | `~/.config/delta`, `~/.config/bat` | Tokyo Night colors for diffs |
| `herdr/config.toml` | `~/.config/herdr/config.toml` | herdr settings |
| `notes/keys.md` | `~/notes/keys.md` | Keys cheat sheet |
| `skills/ticket-plan/` | `~/.claude/skills/ticket-plan`, `~/.codex/skills/ticket-plan` | Skill for Claude Code and Codex: writes a plan of tickets to `~/notes/plans/` in the format the ticket board reads |
| `prs/` | `~/.config/prs` | `pr_review.py`: the PR review board's backend (review folders, checkout into a review worktree, the expert chat) and the skill's helper |
| `research/` | `~/.config/research` | `research.py`: the research board's backend (research folders, the researcher chat, signing off into a plan) and the skill's helper |
| `skills/research/` | `~/.claude/skills/research`, `~/.codex/skills/research` | Skill for Claude Code and Codex: researches an idea online and in your code and notes, grills you one question at a time, and drafts the tickets in `~/notes/research/<slug>/research.md` |
| `data/` | `~/.config/data` | `data.py`: the data board's backend (read-only ClickHouse queries over HTTP with limits, saved with their results, charts, notebook export, the analyst chat) |
| `skills/pr-review/` | `~/.claude/skills/pr-review`, `~/.codex/skills/pr-review` | Skill for Claude Code and Codex: analyses a GitHub PR or GitLab MR from its URL and writes `~/notes/pr-reviews/<owner>-<repo>-<n>/review.md` for the PR review board |

Everything except the lazygit config is a symlink into this repo. Editing either side changes the same file: commit here to keep it.

**lazygit is the exception.** Its config can't use `~` or `$HOME` in its menu conditions, so the repo holds a template with `@HOME@`. Edit `lazygit/config.yml` here, then run `./install.sh --no-brew` to write it.

Plans (`~/notes/plans/`), research (`~/notes/research/`), data investigations (`~/notes/data/`), PR reviews (`~/notes/pr-reviews/`), review logs (`~/notes/reviews/<repo>/`) and ticket analyses and chats (`~/notes/tickets/<plan>/`) aren't part of this repo.

## Ticket board

1. Ask Claude Code or Codex to plan some work. The `ticket-plan` skill writes `~/notes/plans/<name>.md` and checks it with `board.py check`.
2. In Neovim, `Space ft` lists the plans; pick one. With no plans it says so and stops.
3. Browse the tickets: dependency graph and Codex's analysis (work, complexity, risks, refinement questions scored 1–5).
4. Work them with two kinds of agents. The **Coordinator** (Claude Code, one per plan, always visible) knows the plan, records decisions, briefs and unblocks; it never implements. A **task agent** (Codex in the ticket's worktree and its own herdr tab) implements one ticket from the Coordinator's briefing. `s` starts one. Task agents need Neovim running inside herdr.
   Merging: by default the Coordinator fast-forwards main locally once you say merge. With `merge: pr` in the plan's front matter, every ticket goes through a pull request instead (GitHub, or a GitLab merge request with `glab`). The Coordinator pushes the ticket's branch and opens the PR (`board.py pr`), since task agents have no network. Once you say merge, it merges the PR itself (`board.py prmerge`). The merge is refused for a draft, failing or running checks, conflicts, requested changes, or a PR whose head isn't the commit it checked. Nothing is forced and no admin override is used.
5. Learn from it. The Coordinator writes each done ticket's key learnings (`K`) and runs retros with the agents (`R`), saved as Markdown next to the briefings. They feed back through search: each briefing request carries the best-matching excerpts from every plan's learnings and retros, and both agents can call the `search_learnings` tool (SQLite FTS5; the index is a cache in `~/.cache/notes-search/`, rebuilt from the files as they change).

To put a plan that lives in a repo on the board, link it in: `ln -s ~/code/<repo>/docs/PLAN.md ~/notes/plans/<repo>.md`.

## Research board

From an idea to a plan the ticket board can run.

1. In Neovim, `Space fr` lists your research; pick one or `＋ New research…` (title and the idea in a sentence or two). You can also start from Claude Code or Codex: "research <idea>" (the `research` skill).
2. The researcher (Claude Code) reads up on it: the web (prior art, libraries, docs, pitfalls), your code in `~/code`, your plans and earlier research, past learnings and retros (`search_learnings`), and your GitHub. It writes a first draft and maps the open decisions as a design tree.
3. It grills you **one question at a time**, each with its recommended answer: `y` accepts it, `c` answers in your own words, `a` asks about whatever is under the cursor. Each answer becomes a decision and updates the problem, solution and tasks.
4. The board shows each part of `research.md` in its own pane: problem and goal, solution, sources (online and internal; `Enter` opens one), the tasks and the selected task's details, the current question with what's next and what's decided, and the chat. A pane the researcher just changed is marked `● updated`; `z` zooms a pane.
5. `S` signs off: the tasks become a plan in `~/notes/plans/<slug>.md` in the ticket board's format (Goal; Context from the problem, solution and decisions; the tickets), checked by the ticket board, which it can open straight away (`T`).

Everything stays in `~/notes/research/<slug>/`: `research.md`, `chat.md` and the researcher's longer `notes/`. The researcher only writes there. It never changes code, never posts anything, and never signs off for you. A long research run carries on if you close the board.

## Data board

Investigate a question in ClickHouse with an analyst agent, and see the reasoning, not just the answer.

1. In Neovim, `Space fd`. The first time, it asks for a ClickHouse connection (name, URL, user, password, database), tests it and saves it in `~/.config/data-board/connections.toml`, readable only by you; `＋ Add a connection…` in the list adds more. Environment variables work too (`CLICKHOUSE_URL`, `CLICKHOUSE_USER`, `CLICKHOUSE_PASSWORD`, `CLICKHOUSE_DATABASE`). Use a read-only ClickHouse user if you can.
2. Pick an investigation, or start one with your question.
3. The analyst (Claude Code) reads the schema and what's known about the database, checks the data, states hypotheses, and tests them with queries. Every finding cites its queries (`[Q4]`), and every query is saved with its purpose and result.
4. The board shows the question, answer, findings and hypotheses (✓ supported, ✗ refuted, ? testing); the schema; the queries; the selected query's result with a text chart (sparklines per group on one scale, bars); and the chat. `Enter` on a finding shows its query; `w` asks why; `e` edits a query and `R` reruns it; `v` opens a real chart (Vega-Lite) in the browser; `x` exports the investigation as a notebook.

Queries are read-only (`readonly=1`, one statement, no writes) with limits on time, result rows and bytes read. A query that would scan more than `DATA_MAX_READ_ROWS` rows (2 billion by default) is held back until you approve it with `R`. Everything stays in `~/notes/data/<slug>/`; what's learned about each database (table meanings, gotchas) is kept in `~/notes/data/_knowledge/` for the next investigation.

## Notebooks

Open a `.ipynb` in Neovim and it shows as Python with `# %%` cells (jupytext). `Space ri` starts its Jupyter kernel and `Space rr` runs the cell, with the output under it (molten); outputs are saved back into the `.ipynb`. Plots draw inline where the terminal allows it (Ghostty, outside herdr; `Space rI` explains how to check inside herdr), otherwise they open in a viewer. The kernel's packages live in `~/.local/share/nvim-jupyter-venv` (pandas, matplotlib, plotly, clickhouse-connect); register a project's own with `.venv/bin/python -m ipykernel install --user --name <project>`.

## PR review board

1. Give Claude Code or Codex a PR or MR URL: "review https://github.com/acme/api/pull/482". The `pr-review` skill reads the PR with `gh` or `glab`: description, diff, commits, discussion, checks, linked issues and the earlier changes to the same code. It writes a concise analysis to `~/notes/pr-reviews/<owner>-<repo>-<n>/review.md` and checks the format.
2. In Neovim, `Space fp` lists the reviews; pick one. With none it says so and stops.
3. The board shows:
   - the changed files in reading order, each with a note, and the expert's inline comments (bug, risk, question, nit, good), which also show under their lines in the diff (`D`) and in opened files (`Enter`); ask the expert to add more ("comment on X");
   - the analysis: summary, goal, what changed, history, risks, questions for the author;
   - the verdict;
   - a chat with an expert (Claude Code) that has read the analysis and can read the PR and the code.
4. `Enter` on a file opens it, and `D` diffs the PR against its base. Both first check the PR out (or `g` does it) into its own worktree, `<clone>-reviews/pr-<n>`, detached at the PR's head, so your own checkout is never touched.
5. `u` checks for new commits on the PR, updates the worktree, and has the expert update the analysis. `V` asks it to reassess the verdict.

6. Each comment has a thread: `]m` / `c` in the diff open it at the bottom. Discuss it with the expert, who rewords it as you agree, or `x` drops it. `S` lists every comment: mark the ones to post with `Space`, then the `Post N marked comments` button posts them as one review on the PR, after you confirm.

Everything a review produces stays in its folder: `review.md`, `chat.md` and `threads/<file>-<line>.md` (plus `.session.json`, the expert's session). The expert only reads, and edits `review.md`. It never runs the PR's code and never posts to GitHub or GitLab: only the board's post button does, after you confirm.
