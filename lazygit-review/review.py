#!/usr/bin/env python3
"""GitHub-style review comments for lazygit.

Comments are written into the code as `<comment-prefix> REVIEW: <text>` above the
line they refer to, so coding agents can find and address them (see CLAUDE.md).

Subcommands (paths are relative to the repo root, as lazygit passes them):
  lines <path> [--commit SHA]           list changed lines under <path> (file or folder)
                                        as "<file>:<line>\t<label>"
  add <file>:<line> <text> [--commit SHA]  insert a REVIEW comment above that line
  note <text> [--commit SHA]            append a general comment to REVIEW.md
  list                                  print open REVIEW comments in every worktree
  open                                  list comments as "<abs-path>:<line>\t<label>"
  resolve <abs-path>:<line>             delete that REVIEW comment (and its REPLY lines)

  agents [--commit SHA]                 list agents running in the target worktree (for a menu)
  ask <file>:<line> <agent> <text> [--commit SHA]
                                        send a question about that line to the agent and
                                        print its reply (agent "none": leave a REVIEW comment)
  mainlines <path> <commit-path> <SHA>  `lines` for the diff panel (uncommitted or commit file)

  log [--commit SHA]                    print this ticket's review log (~/notes/reviews/<repo>/)

Review chat (X → T: Neovim with the file on top and the chat below; review_chat.lua):
  chattargets --files=P --cfile=P --sha=SHA [--count]   files that can be opened ("@sha@file" or "file")
  chatagents  (same flags) [--target=T] [--count]       agents in the target's worktree
  chat        (same flags) [--target=T] [--agent=ID]    open the chat in Neovim
  send --agent=ID --file=F --line=N [--commit=SHA] --mode=first|moved|follow   (question on stdin)
  snapshot --file=F [--commit=SHA]      the worktree's current file, changes since SHA marked (JSON)

With --commit, comments go to the worktree that has that commit checked out
(the current one if it does), so you can review a branch's commits from main.
"""

import difflib
import glob
import json
import os
import re
import shutil
import subprocess
import tempfile
import sys
import time

MARKER_RE = re.compile(r"(#|//|--|<!--|/\*|;)\s*(REVIEW|REPLY):")
SKIP_FILES = {"CLAUDE.md", "AGENTS.md"}

HASH = "#"
SLASH = "//"
DASH = "--"
COMMENT_STYLE = {
    **dict.fromkeys(
        ".py .sh .bash .zsh .rb .pl .r .yml .yaml .toml .cfg .conf .tf .nix .ex .exs".split(),
        (HASH, ""),
    ),
    **dict.fromkeys(
        ".js .jsx .ts .tsx .mjs .cjs .go .rs .java .kt .kts .scala .swift .c .h .cc .cpp .hpp "
        ".cs .php .dart .zig .proto .jsonc".split(),
        (SLASH, ""),
    ),
    **dict.fromkeys(".lua .sql .hs .elm".split(), (DASH, "")),
    **dict.fromkeys(".html .htm .xml .md .markdown .vue .svelte".split(), ("<!--", " -->")),
    **dict.fromkeys(".css .scss .less".split(), ("/*", " */")),
    ".ini": (";", ""),
}


def die(msg):
    print(msg, file=sys.stderr)
    sys.exit(1)


def git(*args, check=True):
    res = subprocess.run(["git", *args], capture_output=True, text=True)
    if check and res.returncode != 0:
        die(res.stderr.strip() or f"git {' '.join(args)} failed")
    return res


def repo_root():
    return git("rev-parse", "--show-toplevel").stdout.strip()


def worktrees():
    """Return [(path, head_sha, branch)] for every worktree, current one first."""
    out, cur = [], {}
    for line in git("worktree", "list", "--porcelain").stdout.splitlines() + [""]:
        if not line:
            if cur.get("worktree") and "bare" not in cur and "prunable" not in cur:
                out.append((cur["worktree"], cur.get("HEAD", ""),
                            cur.get("branch", "").removeprefix("refs/heads/") or "detached"))
            cur = {}
            continue
        key, _, val = line.partition(" ")
        cur[key] = val
    here = os.path.realpath(os.getcwd())
    out.sort(key=lambda w: os.path.realpath(w[0]) != here)
    return out


def worktree_for_commit(commit):
    """Switch into the worktree whose checkout contains <commit>; return its label."""
    for path, head, branch in worktrees():
        if head and git("merge-base", "--is-ancestor", commit, head, check=False).returncode == 0:
            if os.path.realpath(path) != os.path.realpath(os.getcwd()):
                os.chdir(path)
                return f" (worktree {branch})"
            return ""
    # Rewritten (the agent amended or rebased): the worktree whose branch used to point at it.
    for path, head, branch in worktrees():
        if branch == "detached":
            continue
        hist = git("reflog", "show", "--format=%H", f"refs/heads/{branch}", check=False).stdout.split()
        if any(h.startswith(commit) or commit.startswith(h) for h in hist):
            if os.path.realpath(path) != os.path.realpath(os.getcwd()):
                os.chdir(path)
                return f" (worktree {branch}; that commit was since rewritten)"
            return ""
    # Opened from the review chat: it knows its worktree. The commit may have left the branch
    # (the agent amended or rebased); git still has it, so diffs against it keep working.
    chat_tree = os.environ.get("REVIEW_CHAT_WORKTREE")
    if chat_tree and os.path.isdir(chat_tree):
        os.chdir(chat_tree)
        return ""
    die(f"Commit {commit[:8]} isn't checked out in any worktree, so there are no files to "
        "put the comment in. Create a worktree for its branch first (Space gW in Neovim, "
        "or w in lazygit's Worktrees tab).")


def comment_style(path):
    name = os.path.basename(path)
    if name in ("Makefile", "Dockerfile") or name.startswith(".env"):
        return (HASH, "")
    return COMMENT_STYLE.get(os.path.splitext(name)[1].lower(), (HASH, ""))


def read_lines(path):
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read().splitlines(keepends=True)


def diff_lines(diff_text):
    """Yield (path, line_number, sign, text) from a -U0 diff (b/ side)."""
    path = None
    in_hunk = False
    new_line = pos = 0
    for raw in diff_text.splitlines():
        if raw.startswith("diff --git "):
            path, in_hunk = None, False
            continue
        if not in_hunk and raw.startswith("+++ "):
            target = raw[4:]
            path = target[2:] if target.startswith("b/") else None  # None: file deleted
            continue
        m = re.match(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", raw)
        if m:
            in_hunk = True
            start, count = int(m.group(1)), int(m.group(2) or "1")
            new_line = start
            # Pure deletions report the line *before* the gap.
            pos = start if count > 0 else start + 1
            continue
        if not in_hunk or path is None or raw.startswith("\\"):
            continue
        if raw.startswith("+"):
            yield path, new_line, "+", raw[1:]
            new_line += 1
        elif raw.startswith("-"):
            yield path, pos, "-", raw[1:]


DIFF_OPTS = ["-U0", "--no-color", "--no-ext-diff", "--no-renames", "--src-prefix=a/", "--dst-prefix=b/"]


def changed_rows(path, commit=None):
    if not path:
        return []
    if commit:
        diff = git("show", "--format=", *DIFF_OPTS, commit, "--", path, check=False).stdout
        return list(diff_lines(diff))
    has_head = git("rev-parse", "--verify", "-q", "HEAD", check=False).returncode == 0
    base = ["HEAD"] if has_head else ["--cached"]
    rows = list(diff_lines(git("diff", *base, *DIFF_OPTS, "--", path, check=False).stdout))
    untracked = git("ls-files", "-o", "--exclude-standard", "-z", "--", path, check=False).stdout.split("\0")
    for f in sorted(u for u in untracked if u):
        try:
            rows += [(f, i, "+", line.rstrip("\r\n")) for i, line in enumerate(read_lines(f), 1)]
        except (OSError, UnicodeError):
            pass
    return rows


def print_rows(rows, value_prefix="", tag=""):
    many = len({r[0] for r in rows}) > 1
    width = len(str(max(r[1] for r in rows)))
    for f, num, sign, text in rows:
        text = text.replace("\t", "    ")
        where = f"{f}:{num}" if many else f"{num:>{width}}"
        print(f"{value_prefix}{f}:{num}\t{tag}{where} {sign} {text}")


def cmd_lines(path, commit=None):
    rows = changed_rows(path, commit)
    if not rows:
        die(f"No changed lines in {path}")
    print_rows(rows)


def cmd_main_lines(files_path, commit_path, commit):
    """Line picker for the diff panel (lazygit's `main` view), which can't tell whether it shows
    an uncommitted file or a commit's file. Lists whichever has changes; values carry the commit
    as `@<sha>@file:line` so later steps route to the right worktree."""
    groups = []
    if commit and commit_path:
        rows = changed_rows(commit_path, commit)
        if rows:
            groups.append((rows, f"@{commit}@", f"{commit[:7]}  "))
    rows = changed_rows(files_path)
    if rows:
        groups.append((rows, "", "uncommitted  "))
    if not groups:
        die("No changed lines in the file shown in the diff panel")
    for rows, prefix, tag in groups:
        print_rows(rows, prefix, tag if len(groups) > 1 else "")


def cmd_add(loc, text, commit=None):
    path, _, line = loc.rpartition(":")
    text = " ".join(text.split())
    if not text:
        die("Empty comment")
    where = worktree_for_commit(commit) if commit else ""
    if not os.path.isfile(path):
        die(f"{path} doesn't exist in the working tree, so there is nowhere to put the comment")
    line = int(line)
    cur = read_lines(path)
    target = locate_line(path, line, cur, commit)

    ref = cur[target - 1] if target <= len(cur) else (cur[-1] if cur else "")
    indent = re.match(r"[ \t]*", ref).group(0)
    start, end = comment_style(path)
    newline = "\r\n" if ref.endswith("\r\n") else "\n"
    if cur and not cur[-1].endswith(("\n", "\r")) and target > len(cur):
        cur[-1] += newline
    cur.insert(target - 1, f"{indent}{start} REVIEW: {text}{end}{newline}")
    with open(path, "w", encoding="utf-8") as f:
        f.writelines(cur)
    log_event("comment", path, commit, line, text=text, code=ref.rstrip("\r\n"))
    print(f"Added comment at {path}:{target}{where}")


def locate_line(path, line, cur, commit=None):
    """Map a line number (from the working tree, or from <commit>'s version) to the current file."""
    target = line
    if commit:
        # Line numbers come from the commit's version; find the same line now.
        old = git("show", f"{commit}:{path}", check=False).stdout.splitlines(keepends=True)
        expected = old[line - 1] if 0 < line <= len(old) else None
        if expected is not None and not (0 < line <= len(cur) and cur[line - 1] == expected):
            matches = [i + 1 for i, c in enumerate(cur) if c == expected]
            if matches:
                target = min(matches, key=lambda n: abs(n - line))
            else:
                print(f"Warning: line {line} changed since that commit; using line "
                      f"{min(line, len(cur) + 1)}", file=sys.stderr)
    return max(1, min(target, len(cur) + 1))


def cmd_note(text, commit=None):
    text = " ".join(text.split())
    if not text:
        die("Empty comment")
    where = worktree_for_commit(commit) if commit else ""
    new = not os.path.exists("REVIEW.md")
    with open("REVIEW.md", "a", encoding="utf-8") as f:
        if new:
            f.write("# Review\n\nGeneral comments on this change. Delete this file once all are addressed.\n\n")
        f.write(f"- {text}\n")
    print(f"Added to REVIEW.md{where}")


def find_comments(root):
    files = subprocess.run(["git", "-C", root, "ls-files", "-co", "--exclude-standard", "-z"],
                           capture_output=True, text=True).stdout.split("\0")
    for rel in sorted(f for f in files if f):
        path = os.path.join(root, rel)
        if os.path.basename(rel) in SKIP_FILES or rel.endswith("lazygit/review.py"):
            continue
        if not os.path.isfile(path) or os.path.getsize(path) > 2_000_000:
            continue
        try:
            lines = read_lines(path)
        except OSError:
            continue
        for i, line in enumerate(lines, 1):
            m = MARKER_RE.search(line)
            if m:
                yield rel, i, m.group(2), line[m.start():].strip()


def cmd_list():
    found = False
    trees = worktrees()
    for root, _, branch in trees:
        rows = list(find_comments(root))
        note = os.path.join(root, "REVIEW.md")
        if not rows and not os.path.exists(note):
            continue
        found = True
        if len(trees) > 1:
            print(f"== {branch}  ({root})")
        for rel, num, kind, text in rows:
            print(f"{'  ' if kind == 'REPLY' else ''}{rel}:{num}  {text}")
        if os.path.exists(note):
            print("REVIEW.md:")
            with open(note, encoding="utf-8") as f:
                print("  " + f.read().rstrip().replace("\n", "\n  "))
        print()
    if not found:
        print("No open review comments.")


def cmd_open():
    trees = worktrees()
    found = False
    for root, _, branch in trees:
        tag = f"[{branch}] " if len(trees) > 1 else ""
        for rel, num, kind, text in find_comments(root):
            if kind == "REVIEW":
                found = True
                print(f"{os.path.join(root, rel)}:{num}\t{tag}{rel}:{num}  {text}")
    if not found:
        die("No open review comments.")


def cmd_resolve(loc):
    path, _, num = loc.rpartition(":")
    num = int(num)
    lines = read_lines(path)
    if not (0 < num <= len(lines)) or not re.search(r"REVIEW:", lines[num - 1]):
        die(f"{path}:{num} is no longer a REVIEW comment; refresh and try again")
    end = num
    while end < len(lines) and re.search(r"REPLY:", lines[end]) and MARKER_RE.search(lines[end]):
        end += 1
    del lines[num - 1:end]
    with open(path, "w", encoding="utf-8") as f:
        f.writelines(lines)
    print(f"Resolved {path}:{num}")


# ---------------------------------------------------------------------------
# Talking to the worktree's agent (via herdr)
# ---------------------------------------------------------------------------

WAIT_MS = 15 * 60 * 1000  # give up after 15 minutes
LAST_AGENT_FILE = "lazygit-review-chat.json"  # in the git common dir: last agent + exchange


def herdr(*args, check=True):
    try:
        res = subprocess.run(["herdr", *args], capture_output=True, text=True)
    except FileNotFoundError:
        die("herdr isn't installed, so there is no agent to talk to.")
    try:
        data = json.loads(res.stdout or "{}")
    except json.JSONDecodeError:
        data = {}
    if check and (res.returncode != 0 or "error" in data):
        err = data.get("error", {})
        return None, err.get("code") or "error", err.get("message") or res.stderr.strip()
    return data.get("result", {}), None, None


def agents_in(root):
    result, code, msg = herdr("agent", "list")
    if result is None:
        return []
    root = os.path.realpath(root)
    found = []
    for a in result.get("agents", []):
        for key in ("foreground_cwd", "cwd"):
            cwd = a.get(key)
            if cwd and (os.path.realpath(cwd) + "/").startswith(root + "/"):
                found.append(a)
                break
    # Codex first (the usual worker), then most recently active
    found.sort(key=lambda a: (a.get("agent") != "codex", -a.get("state_change_seq", 0)))
    return found


def cmd_agents(commit=None):
    where = worktree_for_commit(commit) if commit else ""
    for a in agents_in(os.getcwd()):
        title = a.get("terminal_title_stripped") or ""
        print(f"{a['pane_id']}\t{a.get('agent', '?')} · {a['pane_id']} · {a.get('agent_status', '?')}"
              f"{' · ' + title if title else ''}")
    print(f"none\tNo agent: leave a REVIEW comment instead{where}")


def transcript_path(agent):
    """Find the agent's session transcript: by session id when herdr knows it,
    otherwise the most recent transcript started in the agent's folder."""
    kind = agent.get("agent")
    session = (agent.get("agent_session") or {}).get("value")
    cwd = os.path.realpath(agent.get("cwd") or agent.get("foreground_cwd") or "")
    if kind == "claude":
        if session:
            hits = glob.glob(os.path.expanduser(f"~/.claude/projects/*/{session}.jsonl"))
        else:
            slug = re.sub(r"[^A-Za-z0-9]", "-", cwd)
            hits = glob.glob(os.path.expanduser(f"~/.claude/projects/{slug}/*.jsonl"))
        return max(hits, key=os.path.getmtime) if hits else None
    if kind == "codex":
        if session:
            hits = glob.glob(os.path.expanduser(f"~/.codex/sessions/*/*/*/rollout-*{session}.jsonl"))
            if hits:
                return max(hits, key=os.path.getmtime)
        recent = sorted(glob.glob(os.path.expanduser("~/.codex/sessions/*/*/*/rollout-*.jsonl")),
                        key=os.path.getmtime, reverse=True)[:50]
        for path in recent:
            try:
                with open(path, encoding="utf-8") as f:
                    meta = json.loads(f.readline()).get("payload") or {}
            except (OSError, ValueError):
                continue
            if os.path.realpath(meta.get("cwd") or "") == cwd:
                return path
    return None


def marker_pair(nonce):
    return f"<<reply-{nonce}>>", f"<<end-{nonce}>>"


def between_markers(text, nonce):
    """The text between the LAST begin/end marker pair (the prompt echo has an earlier pair)."""
    begin, end = marker_pair(nonce)
    e = text.rfind(end)
    if e < 0:
        return None
    b = text.rfind(begin, 0, e)
    if b < 0:
        return None
    inner = text[b + len(begin):e]
    return inner.strip().lstrip("•").strip() or None


def reply_from_transcript(kind, path, offset):
    """Text the agent produced after byte <offset> of its transcript, or None."""
    with open(path, "rb") as f:
        f.seek(offset)
        new = f.read().decode("utf-8", "replace")
    texts, final = [], None
    for line in new.splitlines():
        try:
            d = json.loads(line)
        except json.JSONDecodeError:
            continue
        if kind == "claude":
            msg = d.get("message") or {}
            if d.get("type") == "assistant" and not d.get("isSidechain") and isinstance(msg.get("content"), list):
                texts += [c.get("text", "") for c in msg["content"] if c.get("type") == "text"]
        elif kind == "codex":
            p = d.get("payload") or {}
            if d.get("type") == "event_msg" and p.get("type") == "task_complete" and p.get("last_agent_message"):
                final = p["last_agent_message"]
            elif d.get("type") == "response_item" and p.get("type") == "message" and p.get("role") == "assistant":
                texts += [c.get("text", "") for c in p.get("content", []) if c.get("type") == "output_text"]
    if final:
        return final.strip()
    text = "\n\n".join(t.strip() for t in texts if t.strip())
    return text or None


def send_to_agent(agent_id, prompt):
    nonce = os.urandom(3).hex()
    begin, end = marker_pair(nonce)
    prompt += (f"\n\nFormat: start your answer with {begin} on its own line and finish it with "
               f"{end} on its own line; only the text between them is shown to the user.")
    agent, code, msg = herdr("agent", "get", agent_id)
    if agent is None:
        return None, f"The agent ({agent_id}) is gone: {msg}"
    agent = agent.get("agent", agent)
    status = agent.get("agent_status")
    if status == "blocked":
        return None, (f"The agent ({agent_id}) is waiting for you to approve something in its pane. "
                      "Answer it there, then ask again.")
    if status == "working":
        _, code, msg = herdr("agent", "wait", agent_id, "--timeout", str(WAIT_MS))
        if code:
            return None, f"The agent was still busy after 15 minutes ({code}). Try again later."
        agent = (herdr("agent", "get", agent_id)[0] or {}).get("agent", agent)
        if agent.get("agent_status") == "blocked":
            return None, (f"The agent ({agent_id}) is waiting for you to approve something in its pane. "
                          "Answer it there, then ask again.")

    tpath = transcript_path(agent)
    offset = os.path.getsize(tpath) if tpath else 0

    _, code, msg = herdr("agent", "prompt", agent_id, prompt, "--wait", "--timeout", str(WAIT_MS))
    if code:
        return None, f"Couldn't get a reply from the agent ({code}): {msg}"
    after = (herdr("agent", "get", agent_id)[0] or {}).get("agent", {})
    if after.get("agent_status") == "blocked":
        return None, ("The agent stopped to ask for approval in its pane. "
                      "Answer it there; its reply will be in its pane.")

    if tpath:
        for _ in range(20):  # transcripts can land a moment after the agent goes idle
            text = reply_from_transcript(agent.get("agent"), tpath, offset)
            if text:
                return between_markers(text, nonce) or text, None
            time.sleep(0.25)
    # Fallback: the marked answer on its screen
    text = between_markers(read_screen(agent_id), nonce)
    if text:
        return text, None
    return ("(The agent finished, but its answer couldn't be picked out. Check its pane.)"), None


def read_screen(agent_id):
    res = subprocess.run(["herdr", "agent", "read", agent_id, "--source", "recent-unwrapped",
                          "--lines", "400"], capture_output=True, text=True)
    return res.stdout if res.returncode == 0 else ""


def state_file():
    return os.path.join(git("rev-parse", "--path-format=absolute", "--git-common-dir").stdout.strip(), LAST_AGENT_FILE)


def save_state(**kw):
    with open(state_file(), "w") as f:
        json.dump(kw, f)


def load_state():
    try:
        with open(state_file()) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def line_context(loc, commit=None):
    """(header, snippet, where, branch, commit_subject) for <file>:<line>."""
    path, _, line = loc.rpartition(":")
    where = worktree_for_commit(commit) if commit else ""
    branch = git("rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    header, snippet = f"{path}:{line}", ""
    if os.path.isfile(path):
        cur = read_lines(path)
        target = locate_line(path, int(line), cur, commit)
        header = f"{path}:{target}"
        lo, hi = max(1, target - 5), min(len(cur), target + 5)
        snippet = "".join(f"{'>' if n == target else ' '} {n:>4} {cur[n - 1].rstrip()}\n"
                          for n in range(lo, hi + 1))
    subject = git("log", "-1", "--format=%h %s", commit).stdout.strip() if commit else ""
    return header, snippet, where, branch, subject


# Sent with every review message. Edits inside the worktree need no approval; commits do (the
# sandbox can't write the main repo's .git, and start-task uses that prompt as the commit gate),
# so review changes stay uncommitted until the review is wrapped up (e.g. /address-review).
REVIEW_RULES = (
    "If they ask for a change, make it right away, without asking for confirmation, and leave it "
    "uncommitted (don't commit or amend; it gets committed when the review is wrapped up). If they "
    "only ask a question, answer it without changing code."
)


def first_prompt(ctx, text, surface):
    header, snippet, _, branch, subject = ctx
    return (
        "[Code review from the user, sent from lazygit. Their question is about your work in this "
        f"worktree (branch {branch}).]\n\n"
        + (f"Commit under review: {subject}\n" if subject else "")
        + f"Line: {header}\n"
        + (f"```\n{snippet}```\n\n" if snippet else "\n")
        + f"Question: {text}\n\n"
        f"Reply concisely; your reply is shown to them in {surface}. {REVIEW_RULES}"
    )


def cmd_ask(loc, agent_id, text, commit=None):
    text = text.strip()
    if not text:
        die("Empty question")
    if agent_id == "none":
        cmd_add(loc, text, commit)
        return
    ctx = line_context(loc, commit)
    header, snippet, where = ctx[0], ctx[1], ctx[2]
    reply, err = send_to_agent(agent_id, first_prompt(ctx, text, "a small popup"))
    if err:
        die(err)
    save_state(agent=agent_id, cwd=os.getcwd(), header=header + where, snippet=snippet,
               question=text, answer=reply)
    path, _, line = loc.rpartition(":")
    record_turn(agent_id, path, commit, int(line), text, reply)
    log_event("chat", path, commit, int(line), q=text, a=reply, agent=agent_id,
              agent_kind=agent_kind(agent_id))
    print(f"{header}{where}\n> {text}\n\n{reply}\n\n(Longer conversation? X → T opens the review chat on this file.)")


def cmd_reply(text):  # kept for scripts; the menu now uses the full-screen chat
    state = load_state() or die("You haven't asked an agent anything yet. Use X → t on a line first.")
    reply, err = send_to_agent(state["agent"], f"[Review follow-up from the user, via lazygit] {text}")
    if err:
        die(err)
    print(f"> {text}\n\n{reply}")


# ---------------------------------------------------------------------------
# Review log: ~/notes/reviews/<repo>/<ticket>.md (readable) + .data/<ticket>.jsonl (for the chat)
# One file per ticket (T5-system-tables), outside the repo so it's never tracked.
# ---------------------------------------------------------------------------

REVIEWS_DIR = os.environ.get("REVIEW_LOG_DIR") or os.path.expanduser("~/notes/reviews")


def repo_name():
    common = git("rev-parse", "--path-format=absolute", "--git-common-dir").stdout.strip()
    return os.path.basename(os.path.dirname(common.rstrip("/")))


def log_name(commit=None):
    """T5-system-tables for branch t5/system-tables; else the commit's `Refs: T5`; else the branch."""
    branch = git("rev-parse", "--abbrev-ref", "HEAD", check=False).stdout.strip()
    m = re.match(r"^t(\d+)/(.+)$", branch)
    if m:
        return f"T{m.group(1)}-{m.group(2).replace('/', '-')}"
    if commit:
        body = git("log", "-1", "--format=%B", commit, check=False).stdout
        m = re.search(r"^Refs:\s*(T\d+)", body, re.M | re.I)
        if m:
            return m.group(1).upper()
    m = re.match(r"^t(\d+)-(.+)$", os.path.basename(os.getcwd()))
    if m:
        return f"T{m.group(1)}-{m.group(2)}"
    return re.sub(r"[^\w.-]+", "-", branch or "unknown")


def log_paths(name):
    base = os.path.join(REVIEWS_DIR, repo_name())
    return os.path.join(base, f"{name}.md"), os.path.join(base, ".data", f"{name}.jsonl")


def version_line(path, commit, line):
    """The text of <line> in <commit>'s version of <path> (or the working file)."""
    if commit:
        lines = git("show", f"{commit}:{path}", check=False).stdout.splitlines()
    else:
        try:
            lines = [l.rstrip("\r\n") for l in read_lines(path)]
        except OSError:
            lines = []
    return lines[line - 1] if 0 < line <= len(lines) else ""


def load_log(name):
    _, data = log_paths(name)
    out = []
    try:
        with open(data, encoding="utf-8") as f:
            for raw in f:
                try:
                    out.append(json.loads(raw))
                except ValueError:
                    pass
    except OSError:
        pass
    return out


def render_log(name, records):
    title = name.replace("-", " — ", 1) if re.match(r"^T\d+-", name) else name
    out = [f"# {title}: review log", "",
           f"_{repo_name()} · conversations with agents and REVIEW comments, newest last._", ""]
    prev = None
    for r in records:
        head = (r.get("file"), r.get("line"), r.get("commit"))
        if head != prev:
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(r.get("ts", 0)))
            sha = (r.get("commit") or "uncommitted")[:7]
            out += [f"## {when} · {r.get('file')}:{r.get('line')} · {sha}", ""]
            if r.get("code", "").strip():
                lang = os.path.splitext(r.get("file") or "")[1].lstrip(".")
                out += [f"```{lang}", r["code"], "```", ""]
            prev = head
        if r.get("kind") == "comment":
            out += [f"> **REVIEW comment:** {r.get('text', '')}", ""]
        else:
            out += [f"**you:** {r.get('q', '')}", "", f"**{r.get('agent_kind') or 'agent'}:**", "",
                    r.get("a", "").strip(), ""]
    return "\n".join(out)


def log_event(kind, path, commit, line, **fields):
    """Append to the ticket's review log. Never fails the caller."""
    try:
        name = log_name(commit)
        md, data = log_paths(name)
        os.makedirs(os.path.dirname(data), exist_ok=True)
        rec = {"ts": time.time(), "kind": kind, "file": path, "line": line, "commit": commit,
               "branch": git("rev-parse", "--abbrev-ref", "HEAD", check=False).stdout.strip(),
               "code": version_line(path, commit, line), **fields}
        with open(data, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")
        with open(md, "w", encoding="utf-8") as f:
            f.write(render_log(name, load_log(name)))
    except Exception as e:  # the log is a nice-to-have; don't break a review over it
        print(f"(couldn't write the review log: {e})", file=sys.stderr)


def line_history(path, commit, content):
    """Past log entries for <path>, placed on lines of <content> (the version being shown) by
    matching the code text, nearest to the original line number when it appears more than once."""
    name = log_name(commit)
    out = []
    for r in load_log(name):
        if r.get("file") != path:
            continue
        code, line = r.get("code", ""), r.get("line") or 1
        outdated = False
        if code.strip():
            hits = [i + 1 for i, l in enumerate(content) if l == code]
            if not hits:
                hits = [i + 1 for i, l in enumerate(content) if l.strip() == code.strip()]
            if not hits:  # the line was edited (e.g. the agent fixed it): most similar line nearby
                near = range(max(1, line - 30), min(len(content), line + 30) + 1)
                scored = [(difflib.SequenceMatcher(None, code.strip(), content[n - 1].strip()).ratio(), -abs(n - line), n)
                          for n in near if content[n - 1].strip()]
                best = max(scored, default=None)
                if best and best[0] >= 0.6:
                    hits = [best[2]]
                else:  # the code is gone (e.g. deleted): keep the thread near where it was, marked outdated
                    hits, outdated = [line], True
            line = min(hits, key=lambda n: abs(n - line))
        elif r.get("commit") != commit:
            continue
        line = max(1, min(line, len(content)))
        out.append({"line": line, "outdated": outdated, "code": code, "ts": r.get("ts"), "kind": r.get("kind"), "q": r.get("q"),
                    "a": r.get("a"), "text": r.get("text"), "agent_kind": r.get("agent_kind")})
    return out, log_paths(name)[0]


def cmd_log(commit=None):
    if commit:
        worktree_for_commit(commit)
    name = log_name(commit)
    md, _ = log_paths(name)
    if not os.path.isfile(md):
        die(f"No review log for {name} yet ({md}).")
    print(f"{md}\n\n" + open(md, encoding="utf-8").read())


# ---------------------------------------------------------------------------
# Review chat in Neovim (X → T). The Lua side is ~/.config/nvim/lua/review_chat.lua.
# ---------------------------------------------------------------------------

CHATS_FILE = "lazygit-review-chats.json"  # per agent+file: turns shown when the chat reopens


def chats_path():
    return os.path.join(git("rev-parse", "--path-format=absolute", "--git-common-dir").stdout.strip(),
                        CHATS_FILE)


def load_chats():
    try:
        with open(chats_path()) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def chat_key(agent_id, path, commit):
    return f"{agent_id}|{commit or ''}|{path}"


def record_turn(agent_id, path, commit, line, question, answer):
    chats = load_chats()
    c = chats.setdefault(chat_key(agent_id, path, commit), {"turns": []})
    c["turns"].append({"q": question, "a": answer, "line": line})
    c["turns"] = c["turns"][-50:]
    c["line"], c["updated"] = line, time.time()
    keep = sorted(chats, key=lambda k: chats[k].get("updated", 0))[-40:]
    with open(chats_path(), "w") as f:
        json.dump({k: chats[k] for k in keep}, f)


def agent_kind(agent_id):
    info, _, _ = herdr("agent", "get", agent_id)
    return ((info or {}).get("agent") or {}).get("agent") or "agent"


def parse_target(target):
    m = re.match(r"^@([0-9a-f]{7,40})@(.+)$", target or "")
    return (m.group(1), m.group(2)) if m else (None, target)


def chat_targets(files, cfile, sha, panel=None):
    if panel == "main":
        # The diff panel always shows one file; a folder here is just a stale selection in a list
        # (Enter on a folder doesn't open a diff), so drop it.
        files = files if files and os.path.isfile(files) else None
        if cfile and sha and git("ls-tree", sha, "--", cfile, check=False).stdout.startswith("040000"):
            cfile = None
    out = []
    if sha and cfile:
        seen = list(dict.fromkeys(r[0] for r in changed_rows(cfile, sha) if r[0]))
        out += [(f"@{sha}@{f}", f"{sha[:7]}  {f}") for f in seen]
    if files:
        seen = list(dict.fromkeys(r[0] for r in changed_rows(files) if r[0]))
        have = {v.split("@")[-1] for v, _ in out}
        out += [(f, f"uncommitted  {f}") for f in seen if not (panel == "main" and f in have)]
    return out


def resolve_target(opts):
    if opts.get("target"):
        return opts["target"]
    targets = chat_targets(opts.get("files"), opts.get("cfile"), opts.get("sha"), opts.get("panel"))
    if not targets:
        die("No changed file to open: select a changed file (or open its diff) first.")
    return targets[0][0]


def count_only(fn, opts):
    """For lazygit prompt conditions: print how many rows `fn` gives, never fail (an error here
    shows up as an unreadable template error; let the menu's own command report it instead)."""
    try:
        print(len(fn(opts)))
    except SystemExit:
        print(0)


def cmd_chattargets(opts):
    if "count" in opts:
        return count_only(lambda o: chat_targets(o.get("files"), o.get("cfile"), o.get("sha"), o.get("panel")), opts)
    targets = chat_targets(opts.get("files"), opts.get("cfile"), opts.get("sha"), opts.get("panel"))
    if not targets:
        die("No changed file to open: select a changed file (or open its diff) first.")
    for value, label in targets:
        print(f"{value}\t{label}")


def chat_agent_rows(opts):
    commit, _ = parse_target(resolve_target(opts))
    if commit:
        worktree_for_commit(commit)
    rows = []
    for a in agents_in(os.getcwd()):
        title = a.get("terminal_title_stripped") or ""
        rows.append((a["pane_id"], f"{a.get('agent', '?')} · {a['pane_id']} · {a.get('agent_status', '?')}"
                                   f"{' · ' + title if title else ''}"))
    return rows or [("none", "No agent in this worktree: browse and leave REVIEW comments")]


def cmd_chatagents(opts):
    if "count" in opts:
        return count_only(lambda o: chat_agent_rows(dict(o)), opts)
    rows = chat_agent_rows(dict(opts))
    for value, label in rows:
        print(f"{value}\t{label}")


def cmd_chat(opts):
    target = resolve_target(opts)
    agent_id = opts.get("agent") or chat_agent_rows(dict(opts, target=target))[0][0]
    commit, path = parse_target(target)
    where = worktree_for_commit(commit) if commit else ""
    if commit:
        content = git("show", f"{commit}:{path}", check=False).stdout
    else:
        try:
            content = "".join(read_lines(path))
        except OSError:
            content = ""
    rows = changed_rows(path, commit)
    added = sorted({n for f, n, sign, _ in rows if sign == "+"})
    removed = sorted({n for f, n, sign, _ in rows if sign == "-"})

    kind = agent_kind(agent_id) if agent_id != "none" else None
    chat = load_chats().get(chat_key(agent_id, path, commit), {})
    start = chat.get("line") or (added[0] if added else removed[0] if removed else 1)
    session = {
        "script": os.path.abspath(__file__),
        "python": sys.executable,
        "repo": os.getcwd(),
        "file": path,
        "commit": commit,
        "commit_label": git("log", "-1", "--format=%h %s", commit).stdout.strip() if commit else None,
        "where": where.strip(" ()"),
        "branch": git("rev-parse", "--abbrev-ref", "HEAD").stdout.strip(),
        "agent": None if agent_id == "none" else agent_id,
        "agent_kind": kind or "agent",
        "content": content.splitlines(),
        "added": added,
        "removed": removed,
        "start_line": start,
        "turns": chat.get("turns", []),
    }
    session["history"], session["log"] = line_history(path, commit, session["content"])
    if commit:
        try:
            now = [l.rstrip("\r\n") for l in read_lines(path)]
        except OSError:
            now = []
        session["changed_since"] = now != session["content"]
    out = os.path.join(tempfile.gettempdir(), f"lazygit-review-chat-{os.getpid()}.json")
    with open(out, "w") as f:
        json.dump(session, f)
    nvim = shutil.which("nvim") or die("Neovim (nvim) isn't installed.")
    os.environ["REVIEW_CHAT_WORKTREE"] = os.getcwd()  # inherited by the chat's review.py calls
    os.execv(nvim, ["nvim", "-c", f"lua require('review_chat').open({json.dumps(out)})"])


def cmd_send(opts):
    agent_id, path, line = opts.get("agent"), opts.get("file"), int(opts.get("line") or 1)
    commit, mode = opts.get("commit") or None, opts.get("mode", "follow")
    text = sys.stdin.read().strip()
    if not (agent_id and path and text):
        die("send needs --agent, --file and a question on stdin")
    loc = f"{path}:{line}"
    if mode == "first":
        prompt = first_prompt(line_context(loc, commit), text,
                              "a chat window in Neovim (Markdown is rendered)")
    elif mode == "moved":
        header, snippet = line_context(loc, commit)[:2]
        prompt = (f"[Review follow-up from the user, via lazygit. They are now looking at {header}. "
                  f"{REVIEW_RULES}]\n"
                  + (f"```\n{snippet}```\n\n" if snippet else "\n") + text)
    else:
        if commit:
            worktree_for_commit(commit)
        prompt = f"[Review follow-up from the user, via lazygit. {REVIEW_RULES}]\n{text}"
    reply, err = send_to_agent(agent_id, prompt)
    if err:
        die(err)
    record_turn(agent_id, path, commit, line, text, reply)
    log_event("chat", path, commit, line, q=text, a=reply, agent=agent_id, agent_kind=agent_kind(agent_id))
    print(reply)


def cmd_snapshot(opts):
    """The worktree's current version of a file, with what changed since <commit> (the agent's
    fixes) marked; the chat switches to this when the file moves on under it."""
    path, commit = opts.get("file"), opts.get("commit") or None
    if commit:
        worktree_for_commit(commit)
    try:
        content = [l.rstrip("\r\n") for l in read_lines(path)]
    except OSError:
        content = []
    if commit:
        rows = list(diff_lines(git("diff", commit, *DIFF_OPTS, "--", path, check=False).stdout))
    else:
        rows = changed_rows(path)
    history, _ = line_history(path, None, content)
    print(json.dumps({
        "content": content,
        "added": sorted({n for _, n, sign, _ in rows if sign == "+"}),
        "removed": sorted({n for _, n, sign, _ in rows if sign == "-"}),
        "history": history,
    }))


def parse_opts(args):
    opts = {}
    for a in args:
        if a.startswith("--"):
            key, _, val = a[2:].partition("=")
            opts[key] = val
    return opts


def main(argv):
    os.chdir(repo_root())
    commit = None
    if "--commit" in argv:
        i = argv.index("--commit")
        commit = argv[i + 1]
        del argv[i:i + 2]
    for i, a in enumerate(argv):  # `@<sha>@file:line` from the diff-panel picker
        m = re.match(r"^@([0-9a-f]{7,40})@(.+)$", a)
        if m:
            argv[i], commit = m.group(2), commit or m.group(1)
    if not argv:
        die(__doc__)
    cmd, args = argv[0], argv[1:]
    try:
        if cmd == "lines" and len(args) == 1:
            cmd_lines(args[0], commit)
        elif cmd == "add" and len(args) >= 2:
            cmd_add(args[0], " ".join(args[1:]), commit)
        elif cmd == "note" and args:
            cmd_note(" ".join(args), commit)
        elif cmd == "agents" and len(args) <= 1:  # optional loc, only to carry @sha@
            cmd_agents(commit)
        elif cmd == "mainlines" and len(args) == 3:
            cmd_main_lines(*args)
        elif cmd in ("chattargets", "chatagents", "chat", "send", "snapshot"):
            {"chattargets": cmd_chattargets, "chatagents": cmd_chatagents,
             "chat": cmd_chat, "send": cmd_send, "snapshot": cmd_snapshot}[cmd](parse_opts(args))
        elif cmd == "ask" and len(args) >= 3:
            cmd_ask(args[0], args[1], " ".join(args[2:]), commit)
        elif cmd == "reply" and args:
            cmd_reply(" ".join(args))
        elif cmd == "log" and not args:
            cmd_log(commit)
        elif cmd == "list":
            cmd_list()
        elif cmd == "open":
            cmd_open()
        elif cmd == "resolve" and len(args) == 1:
            cmd_resolve(args[0])
        else:
            die(__doc__)
    except BrokenPipeError:
        pass


if __name__ == "__main__":
    main(sys.argv[1:])
