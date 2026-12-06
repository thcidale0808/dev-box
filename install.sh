#!/usr/bin/env bash
# Install these dotfiles on this Mac. Safe to run again (e.g. after editing lazygit/config.yml).
#
#   ./install.sh            install tools (Homebrew) and link the configs
#   ./install.sh --no-brew  only link the configs
#
# Existing files that would be replaced are moved aside as <name>.pre-dotfiles-<time>.
set -euo pipefail

REPO="$(cd "$(dirname "$0")" && pwd)"
STAMP="$(date +%Y%m%d-%H%M%S)"
LAZYGIT_DIR="$HOME/Library/Application Support/lazygit"

say() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }

# Move whatever is at $1 out of the way, unless it already points into this repo.
set_aside() {
  local target="$1"
  if [ -L "$target" ] && [[ "$(readlink "$target")" == "$REPO"/* ]]; then
    rm "$target"
  elif [ -e "$target" ] || [ -L "$target" ]; then
    mv "$target" "$target.pre-dotfiles-$STAMP"
    echo "    moved the old one to $target.pre-dotfiles-$STAMP"
  fi
}

link() { # link <repo path> <target>
  mkdir -p "$(dirname "$2")"
  set_aside "$2"
  ln -s "$REPO/$1" "$2"
  echo "    $2 -> $1"
}

if [ "${1:-}" != "--no-brew" ]; then
  if ! command -v brew >/dev/null; then
    say "Installing Homebrew"
    /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
    eval "$(/opt/homebrew/bin/brew shellenv)"
  fi
  say "Installing tools (Brewfile)"
  brew bundle --file="$REPO/Brewfile"
fi

say "Linking configs"
link nvim            "$HOME/.config/nvim"
link lazygit-review  "$HOME/.config/lazygit-review"
link tickets         "$HOME/.config/tickets"
link prs             "$HOME/.config/prs"
link research        "$HOME/.config/research"
link data            "$HOME/.config/data"
link delta           "$HOME/.config/delta"
link bat             "$HOME/.config/bat"
link herdr/config.toml "$HOME/.config/herdr/config.toml"   # the folder also holds herdr's sessions
link notes/keys.md   "$HOME/notes/keys.md"
link skills/ticket-plan "$HOME/.claude/skills/ticket-plan"   # the plan-writing skill, for Claude Code
link skills/ticket-plan "$HOME/.codex/skills/ticket-plan"    # and for Codex
link skills/pr-review   "$HOME/.claude/skills/pr-review"     # the PR analysis skill, for Claude Code
link skills/pr-review   "$HOME/.codex/skills/pr-review"      # and for Codex
link skills/research    "$HOME/.claude/skills/research"      # the research and grilling skill, for Claude Code
link skills/research    "$HOME/.codex/skills/research"       # and for Codex

say "Writing lazygit config (with your home folder filled in)"
mkdir -p "$LAZYGIT_DIR"
out="$LAZYGIT_DIR/config.yml"
new="$(sed "s|@HOME@|$HOME|g" "$REPO/lazygit/config.yml")"
if [ -e "$out" ] && [ "$(cat "$out")" != "$new" ]; then set_aside "$out"; fi
printf '%s\n' "$new" > "$out"
echo "    $out"

say "Building bat's theme cache (used for syntax colors in diffs)"
bat cache --build >/dev/null 2>&1 || echo "    (bat not installed yet; run: bat cache --build)"

say "Python debugger for Neovim (debugpy)"
if [ ! -x "$HOME/.local/share/debugpy-venv/bin/python" ]; then
  python3 -m venv "$HOME/.local/share/debugpy-venv"
  "$HOME/.local/share/debugpy-venv/bin/pip" install --quiet debugpy
  echo "    created ~/.local/share/debugpy-venv"
else
  echo "    already there"
fi

say "Notebooks in Neovim (jupytext, molten): ~/.local/share/nvim-jupyter-venv and the python3-nvim kernel"
NB="$HOME/.local/share/nvim-jupyter-venv"
if [ ! -x "$NB/bin/python" ]; then
  python3 -m venv "$NB"
  "$NB/bin/pip" install --quiet pynvim jupyter_client ipykernel jupytext nbformat pyperclip pillow cairosvg \
    matplotlib pandas plotly clickhouse-connect
  "$NB/bin/python" -m ipykernel install --user --name python3-nvim --display-name "Python 3 (nvim)" >/dev/null
  echo "    created $NB"
else
  echo "    already there"
fi
mkdir -p "$HOME/Library/Jupyter/runtime"   # where kernels write their connection files
nvim --headless "+Lazy! install" "+Lazy! load molten-nvim" "+UpdateRemotePlugins" +qa >/dev/null 2>&1 || true

mkdir -p "$HOME/notes/reviews" "$HOME/notes/plans" "$HOME/notes/pr-reviews" "$HOME/notes/research" "$HOME/notes/data"

say "Past-learnings search (MCP server notes-search) for Claude Code and Codex"
SEARCH=(python3 "$HOME/.config/tickets/notes_search.py" serve)
if command -v claude >/dev/null; then
  if claude mcp get notes-search >/dev/null 2>&1; then echo "    Claude Code: already registered"
  else claude mcp add --scope user notes-search -- "${SEARCH[@]}" >/dev/null && echo "    Claude Code: registered"; fi
else
  echo "    Claude Code not installed: run ./install.sh --no-brew again after installing it"
fi
if command -v codex >/dev/null; then
  if codex mcp get notes-search >/dev/null 2>&1; then echo "    Codex: already registered"
  else codex mcp add notes-search -- "${SEARCH[@]}" >/dev/null && echo "    Codex: registered"; fi
  # it only reads the notes: let task agents call it without an approval prompt
  python3 - "${CODEX_HOME:-$HOME/.codex}/config.toml" <<'PY'
import sys
p, head = sys.argv[1], "[mcp_servers.notes-search]\n"
s = open(p).read()
if head in s:
    i = s.index(head) + len(head)
    end = s.find("\n[", i)
    if "default_tools_approval_mode" not in s[i:end if end != -1 else len(s)]:
        open(p, "w").write(s[:i] + 'default_tools_approval_mode = "approve"  # read-only search: no prompt\n' + s[i:])
PY
else
  echo "    Codex not installed: run ./install.sh --no-brew again after installing it"
fi

say "Neovim plugins"
if command -v nvim >/dev/null; then
  nvim --headless "+Lazy! restore" +qa >/dev/null 2>&1 && echo "    installed (versions from lazy-lock.json)" \
    || echo "    open nvim once to finish installing plugins"
fi

say "Done. See README.md for the steps that can't be scripted."
