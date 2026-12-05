# dev-box

My macOS dev setup: Neovim, lazygit with a code-review workflow for AI agents, a ticket viewer for `docs/PLAN.md`, and the terminal tools around them.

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

Everything except the lazygit config is a symlink into this repo. Editing either side changes the same file: commit here to keep it.

**lazygit is the exception.** Its config can't use `~` or `$HOME` in its menu conditions, so the repo holds a template with `@HOME@`. Edit `lazygit/config.yml` here, then run `./install.sh --no-brew` to write it.

Plans (`~/notes/plans/`), review logs (`~/notes/reviews/<repo>/`) and ticket analyses and chats (`~/notes/tickets/<plan>/`) aren't part of this repo.

## Ticket board

1. Ask Claude Code or Codex to plan some work. The `ticket-plan` skill writes `~/notes/plans/<name>.md` and checks it with `board.py check`.
2. In Neovim, `Space ft` lists the plans; pick one. With no plans it says so and stops.
3. Browse the tickets: dependency graph and Codex's analysis (work, complexity, risks, refinement questions scored 1–5).
4. Work them with two kinds of agents. The **Coordinator** (Claude Code, one per plan, always visible) knows the plan, records decisions, briefs and unblocks; it never implements. A **task agent** (Codex in the ticket's worktree and its own herdr tab) implements one ticket from the Coordinator's briefing. `s` starts one. Task agents need Neovim running inside herdr.
5. Learn from it. The Coordinator writes each done ticket's key learnings (`K`) and runs retros with the agents (`R`), saved as Markdown next to the briefings. They feed back through search: each briefing request carries the best-matching excerpts from every plan's learnings and retros, and both agents can call the `search_learnings` tool (SQLite FTS5; the index is a cache in `~/.cache/notes-search/`, rebuilt from the files as they change).

To put a plan that lives in a repo on the board, link it in: `ln -s ~/code/<repo>/docs/PLAN.md ~/notes/plans/<repo>.md`.
