# Setting up this dev box (instructions for an agent)

You are setting up this repo's dev environment on a Mac. The human will use it to code with Neovim, review agents' work in lazygit, and track tickets from a project's `docs/PLAN.md`. Work through the steps in order, check each one, and finish with the report described at the end.

## Rules

- **macOS only** (Apple Silicon or Intel). On another OS, stop and say so.
- **Don't delete anything.** `install.sh` moves each config it replaces to `<name>.pre-dotfiles-<time>`. Leave those files in place; the human decides what to do with them.
- **Before running the installer, look at what it will replace** (step 2). If the machine already has real configs there (for example a Neovim setup that isn't from this repo), show the human what's there and get a yes before replacing it.
- **Never commit to this repo or push it** unless the human asks. It's public: never add secrets, tokens, emails or machine-specific paths. Paths in `lazygit/config.yml` must stay as `@HOME@`.
- **Leave the human-only steps to the human** (step 5): logins, passwords, and macOS System Settings.
- If a step fails, don't hand-edit the installed configs to get around it. Fix the cause (missing tool, PATH, permissions), rerun `./install.sh`, and report what happened.

## 1. Prerequisites

```bash
sw_vers                        # macOS version
xcode-select -p                # Command Line Tools (git, compilers for treesitter)
command -v brew || echo "no Homebrew"
```

- **Command Line Tools missing:** run `xcode-select --install`. It opens a dialog the human has to click through. Wait for it to finish.
- **Homebrew missing:** `install.sh` installs it. That asks for the human's password, so tell them it's coming. Afterwards, Homebrew must be on PATH in new shells. On Apple Silicon, check that `~/.zprofile` has `eval "$(/opt/homebrew/bin/brew shellenv)"`; if not, add it.

## 2. Look before replacing

The installer replaces these:

```bash
ls -la ~/.config/nvim ~/.config/lazygit-review ~/.config/tickets ~/.config/delta ~/.config/bat \
       ~/.config/herdr/config.toml ~/notes/keys.md \
       "$HOME/Library/Application Support/lazygit/config.yml" 2>&1
```

- **Missing** or **already a symlink into this repo:** fine, go on.
- **Real files:** list them for the human and ask before going on.

## 3. Install

From the repo root:

```bash
./install.sh            # Homebrew packages (Brewfile) + configs
```

- **Homebrew is already set up the way the human wants**, or they asked to skip it: use `./install.sh --no-brew`. Then check that every tool in the `Brewfile` exists another way.
- **`brew bundle` fails on one package:** install that package alone to see the error. The installer can be rerun safely.

## 4. Verify

Run all of these. Each line says what to expect.

```bash
# The tools are on PATH
for t in nvim lazygit delta bat herdr python3 rg tree-sitter pyright ruff codex claude gh; do
  command -v $t >/dev/null || echo "MISSING: $t"; done        # expect no output

# Configs are linked to this repo
ls -la ~/.config | grep -- '->'                                # nvim, lazygit-review, tickets, delta, bat point into this repo

# lazygit config written with real paths
f="$HOME/Library/Application Support/lazygit/config.yml"
grep -c '@HOME@' "$f"                                          # expect 0
grep -c "$HOME/.config/lazygit-review/review.py" "$f"          # expect > 0
/usr/bin/ruby -ryaml -e 'YAML.load_file(ARGV[0]); puts "yaml ok"' "$f"   # skip if no ruby

# Scripts run
python3 -m py_compile ~/.config/lazygit-review/review.py ~/.config/lazygit-review/version-view.py \
  ~/.config/tickets/tickets.py && echo "scripts ok"
(cd /tmp && python3 ~/.config/tickets/tickets.py)              # expect "Not in a git repository ..." (not a traceback)

# Neovim starts, plugins installed, custom modules load
nvim --headless "+Lazy! restore" +qa
nvim --headless "+lua require('tickets'); require('review_chat'); print('nvim ok')" +qa 2>&1   # expect "nvim ok"
nvim --headless "+lua require('nvim-treesitter').install({ 'python', 'lua', 'vim', 'vimdoc', 'markdown', 'markdown_inline' }):wait(300000)" +qa
nvim --headless "+lua print(vim.inspect({pcall(vim.treesitter.language.add, 'python')}))" +qa 2>&1   # expect { true, true }

# Ticket board: the plan skill is linked for both agents, and the plans folder exists
ls -la ~/.claude/skills/ticket-plan ~/.codex/skills/ticket-plan ~/notes/plans
python3 ~/.config/tickets/board.py plans                       # JSON list of plans (an empty list is fine)

# Research board: the skill is linked for both agents, and the backend runs
ls -la ~/.claude/skills/research ~/.codex/skills/research ~/notes/research
python3 ~/.config/research/research.py list                     # JSON list of research (an empty list is fine)
nvim --headless "+lua require('research_board'); print('research board ok')" +qa 2>&1   # expect "research board ok"

# Data board and notebooks
python3 ~/.config/data/data.py list                             # JSON (an empty list is fine)
nvim --headless "+lua require('data_board'); print('data board ok')" +qa 2>&1   # expect "data board ok"
~/.local/share/nvim-jupyter-venv/bin/jupytext --version        # the notebook venv exists
grep -c molten ~/.local/share/nvim/rplugin.vim                 # molten is registered (non-zero)

# PR review board: the skill is linked for both agents, and the backend runs
ls -la ~/.claude/skills/pr-review ~/.codex/skills/pr-review ~/notes/pr-reviews
python3 ~/.config/prs/pr_review.py list                        # JSON list of reviews (an empty list is fine)
nvim --headless "+lua require('pr_board'); print('pr board ok')" +qa 2>&1   # expect "pr board ok"

# Past-learnings search: registered in both agents, and the server answers
claude mcp get notes-search | grep -i status                   # expect "✔ Connected"
codex mcp get notes-search | grep approval_mode               # expect "default_tools_approval_mode: approve"
python3 ~/.config/tickets/notes_search.py search "test"       # matches, or "No past learnings match." (not a traceback)

# Diff colors
bat --list-themes | grep -i tokyonight                         # expect tokyonight_night
~/.local/share/debugpy-venv/bin/python -c "import debugpy; print('debugpy ok')"
```

**If there's a git repo with `docs/PLAN.md` on the machine** (e.g. the human's project), also run these from inside it:

```bash
python3 ~/.config/tickets/tickets.py graph                     # dependency graph of the tickets
python3 ~/.config/tickets/tickets.py current                   # ticket for this branch, or a "none"/picker message
python3 ~/.config/tickets/board.py check --plan docs/PLAN.md   # plan format check: expect "✓ no problems"
```

## 5. Human-only steps

Don't do these. List them for the human:

1. **Claude Code:** install it if `claude` is missing, and log in. It runs the ticket board's Coordinator.
1. **Codex login:** run `codex` once in a terminal and sign in. The review chat (`X` → `T` in lazygit) and `X` → `t` talk to the Codex agent in each worktree.
2. **GitHub CLI login:** `gh auth login`, if they'll use it.
3. **Ghostty:** open it once and allow it in the macOS security prompt. It includes a font with the icons Neovim and lazygit use.
4. **Spaces shortcuts:** create the Spaces (`Ctrl ↑`, then `+`). Then in System Settings → Keyboard → Keyboard Shortcuts… → Mission Control, tick *Switch to Desktop 1…N*. This enables `Ctrl 1…9`.
5. **Clone their projects:** the ticket and review tools work in any repo with a `docs/PLAN.md` (tickets) and Codex agents in git worktrees (reviews).

## 6. Report

Finish with a short report:

- what was installed, and what was already there;
- which configs were set aside (`*.pre-dotfiles-*` paths);
- every check from step 4 with its result, and anything that failed, with the error;
- the human-only steps that are left.

## Reference

- `README.md`: what each config is and where it's installed.
- `notes/keys.md` (also at `~/notes/keys.md`): every key the human uses.
- `install.sh`: the installer; safe to run again.
