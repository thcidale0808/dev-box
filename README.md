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
4. Builds bat's theme cache, creates the Python debugger venv and installs the Neovim plugins at the versions in `nvim/lazy-lock.json`.

Running it again is safe. Use `./install.sh --no-brew` to skip Homebrew.

### Then, by hand

- **Codex**: run `codex` once and log in. The review chat talks to the Codex agent running in each worktree.
- **Workspaces**: to switch Spaces with `Ctrl 1…9`, create the Spaces (`Ctrl ↑`, then `+`), then tick *Switch to Desktop N* in System Settings → Keyboard → Keyboard Shortcuts… → Mission Control.

## What's where

| In this repo | Installed at | What it is |
|---|---|---|
| `nvim/` | `~/.config/nvim` | Neovim: plugins, keys, the review chat (`lua/review_chat.lua`) and the ticket picker and graph (`lua/tickets.lua`) |
| `lazygit/config.yml` | `~/Library/Application Support/lazygit/config.yml` (written, not linked) | lazygit: delta diffs, full-file views, the `X` review menu, `I` tickets |
| `lazygit-review/` | `~/.config/lazygit-review` | `review.py` (review comments, asking the agent, review chat backend, review log) and `version-view.py` (full-file views) |
| `tickets/` | `~/.config/tickets` | `tickets.py`: reads `docs/PLAN.md` plus git state for the ticket picker, popup and dependency graph |
| `delta/`, `bat/` | `~/.config/delta`, `~/.config/bat` | Tokyo Night colors for diffs |
| `herdr/config.toml` | `~/.config/herdr/config.toml` | herdr settings |
| `notes/keys.md` | `~/notes/keys.md` | Keys cheat sheet |

Everything except the lazygit config is a symlink into this repo. Editing either side changes the same file: commit here to keep it.

**lazygit is the exception.** Its config can't use `~` or `$HOME` in its menu conditions, so the repo holds a template with `@HOME@`. Edit `lazygit/config.yml` here, then run `./install.sh --no-brew` to write it.

Review logs are written to `~/notes/reviews/<repo>/` and aren't part of this repo.
