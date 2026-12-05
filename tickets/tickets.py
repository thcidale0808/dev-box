#!/usr/bin/env python3
"""Ticket reader for a repo's plan (docs/PLAN.md, or the plan in ~/notes/plans/ with `repo:` set
to the repo), with live state from git and herdr.

Shared by the lazygit `I` popup and the Neovim ticket picker (Space ft).

Tickets are `### T<n> — <title>` sections in PLAN.md, read from the *main* worktree
(main holds the up-to-date status). Work on ticket T<n> happens on branch `t<n>/<name>`
in worktree folder `<repo>-worktrees/t<n>-<name>`; commits carry a `Refs: T<n>` footer.

Usage:
  tickets.py list [--json]              all tickets with live state
  tickets.py show <ID> [--md]           one ticket (plain text, or Markdown with --md)
  tickets.py detect [--commit SHA]      print the ticket ID for the current context, or "none"
  tickets.py current [--commit SHA]     show the detected ticket (exit 1 if none)
  tickets.py graph [ID]                 the whole dependency graph, or one ticket's lineage
"""

import json
import os
import re
import subprocess
import sys

PLAN = "docs/PLAN.md"
ID = r"[A-Z][A-Z0-9]*-?\d+"  # T8, PAY-12, ...
HEAD_RE = re.compile(rf"^###\s+({ID})\s+[—–-]+\s+(.*\S)\s*$")
FIELD_RE = re.compile(r"\*\*([^*]+)\*\*:\s*(.*?)(?=\s+·\s+\*\*|$)")
MARKER_RE = re.compile(r"(#|//|--|<!--|/\*|;)\s*REVIEW:")
ICON = {"done": "✓", "review": "●", "progress": "◐", "ready": "○", "blocked": "⊘"}
LABEL = {"done": "done", "review": "in review", "progress": "in progress",
         "ready": "ready", "blocked": "blocked"}


def git(*args, cwd=None):
    res = subprocess.run(["git", *args], capture_output=True, text=True, cwd=cwd)
    return res.stdout.strip() if res.returncode == 0 else ""


# ---------------------------------------------------------------------------
# Repo layout
# ---------------------------------------------------------------------------

def worktrees():
    """[(path, branch)] — the first entry is the main worktree."""
    out, path, branch = [], None, None
    for line in git("worktree", "list", "--porcelain").splitlines() + [""]:
        if line.startswith("worktree "):
            path = line[9:]
        elif line.startswith("branch "):
            branch = line[7:].removeprefix("refs/heads/")
        elif not line and path:
            out.append((path, branch))
            path = branch = None
    return out


def main_worktree():
    trees = worktrees()
    return trees[0][0] if trees else git("rev-parse", "--show-toplevel")


PLANS_DIR = os.path.expanduser(os.environ.get("TICKET_PLANS_DIR") or "~/notes/plans")


def notes_plan(root):
    """The plan in the plans folder whose front matter says `repo: <root>`, if any."""
    import glob
    want = os.path.realpath(root)
    for path in sorted(glob.glob(os.path.join(PLANS_DIR, "*.md")) + glob.glob(os.path.join(PLANS_DIR, "*", "PLAN.md"))):
        try:
            with open(path, encoding="utf-8") as f:
                head = f.read(2000)
        except OSError:
            continue
        m = re.search(r"^repo:\s*(.+?)\s*$", head.split("\n---", 1)[0], re.M) if head.startswith("---") else None
        if m and os.path.realpath(os.path.expanduser(m.group(1).strip("\"'"))) == want:
            return path
    return None


def plan_text():
    """The repo's plan: docs/PLAN.md in the main worktree, else the plans folder's plan for this repo."""
    root = main_worktree()
    if not root:
        sys.exit("Not in a git repository, so there's no plan to read.")
    path = os.path.join(root, PLAN)
    if not os.path.isfile(path):
        path = notes_plan(root) if root else None
    if path:
        with open(path, encoding="utf-8") as f:
            return f.read(), path
    text = git("show", f"main:{PLAN}")
    if text:
        return text, None
    sys.exit(f"No plan found: no {PLAN} in {root}, and no plan in {PLANS_DIR} with `repo: {root}`.")


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------

def parse(text):
    tickets, cur = [], None
    for num, line in enumerate(text.splitlines(), 1):
        m = HEAD_RE.match(line)
        if m:
            cur = {"id": m.group(1), "title": m.group(2), "line": num, "body": [], "fields": {}}
            tickets.append(cur)
            continue
        if cur is None:
            continue
        if line.startswith("## ") or line.startswith("### ") or line.strip() == "---":
            cur = None
            continue
        cur["body"].append(line)
        if line.startswith("- **"):
            for key, val in FIELD_RE.findall(line[2:]):
                cur["fields"][key.strip().lower()] = val.strip()
    for t in tickets:
        while t["body"] and not t["body"][-1].strip():
            t["body"].pop()
        f = t["fields"]
        status = f.get("status", "todo").lower().strip()
        m = re.match(r"(todo|in progress|in review|done)\b", status)  # tolerate "done (merged …)"
        t["status"] = m.group(1) if m else status
        t["owner"] = f.get("owner", "—")
        deps = f.get("depends on", "")
        t["depends"] = re.findall(ID, deps.split("(")[0])
    return tickets


# ---------------------------------------------------------------------------
# Live state
# ---------------------------------------------------------------------------

def herdr_agents():
    try:
        res = subprocess.run(["herdr", "agent", "list"], capture_output=True, text=True, timeout=3)
        return json.loads(res.stdout)["result"]["agents"]
    except Exception:
        return []


def review_count(root):
    files = subprocess.run(["git", "-C", root, "ls-files", "-co", "--exclude-standard", "-z"],
                           capture_output=True, text=True).stdout.split("\0")
    n = 0
    for rel in files:
        if not rel or os.path.basename(rel) in ("CLAUDE.md", "AGENTS.md"):
            continue
        path = os.path.join(root, rel)
        try:
            if os.path.getsize(path) > 2_000_000:
                continue
            with open(path, encoding="utf-8", errors="replace") as f:
                n += sum(1 for line in f if MARKER_RE.search(line))
        except OSError:
            continue
    if os.path.isfile(os.path.join(root, "REVIEW.md")):
        n += 1
    return n


def add_live(tickets):
    trees = {branch: path for path, branch in worktrees() if branch}
    branches = git("for-each-ref", "--format=%(refname:short)", "refs/heads/").splitlines()
    agents = herdr_agents()
    done = {t["id"] for t in tickets if t["status"] == "done"}
    for t in tickets:
        prefix = t["id"].lower() + "/"
        t["branch"] = next((b for b in branches if b.startswith(prefix)), None)
        t["worktree"] = trees.get(t["branch"]) if t["branch"] else None
        t["ahead"] = int(git("rev-list", "--count", f"main..{t['branch']}") or 0) if t["branch"] else 0
        t["agents"], t["reviews"] = [], 0
        if t["worktree"]:
            root = os.path.realpath(t["worktree"]) + "/"
            for a in agents:
                cwd = a.get("foreground_cwd") or a.get("cwd") or ""
                if (os.path.realpath(cwd) + "/").startswith(root):
                    t["agents"].append(f"{a.get('agent', '?')} ({a.get('agent_status', '?')})")
            t["reviews"] = review_count(t["worktree"])
        t["waiting"] = [d for d in t["depends"] if d not in done]
        if t["status"] == "done":
            t["state"] = "done"
        elif t["branch"] and t["ahead"] > 0:
            t["state"] = "review"
        elif t["branch"]:
            t["state"] = "progress"
        elif all(d in done for d in t["depends"]):
            t["state"] = "ready"
        else:
            t["state"] = "blocked"
    return tickets


REVIEWS_DIR = os.environ.get("REVIEW_LOG_DIR") or os.path.expanduser("~/notes/reviews")


def review_log(t):
    """(entries, path) of the ticket's review log written by the lazygit review chat."""
    if not t["branch"]:
        return 0, None
    name = f"{t['id']}-{t['branch'].split('/', 1)[1].replace('/', '-')}"
    base = os.path.join(REVIEWS_DIR, os.path.basename(main_worktree()))
    try:
        with open(os.path.join(base, ".data", f"{name}.jsonl"), encoding="utf-8") as f:
            return sum(1 for line in f if line.strip()), os.path.join(base, f"{name}.md")
    except OSError:
        return 0, None


def live_summary(t):
    parts = [LABEL[t["state"]]]
    if t["branch"]:
        parts.append(f"branch {t['branch']}")
        parts.append(f"{t['ahead']} commit{'s' if t['ahead'] != 1 else ''} ahead of main")
    if t["agents"]:
        parts.append("agent " + ", ".join(t["agents"]))
    elif t["worktree"]:
        parts.append("no agent running")
    if t["reviews"]:
        parts.append(f"{t['reviews']} open REVIEW comment{'s' if t['reviews'] != 1 else ''}")
    if t["state"] == "blocked":
        parts.append("waiting on " + ", ".join(t["waiting"]))
    n, _ = review_log(t)
    if n:
        parts.append(f"{n} review note{'s' if n != 1 else ''}")
    return " · ".join(parts)


# ---------------------------------------------------------------------------
# Dependency graph
# ---------------------------------------------------------------------------

def graph_maps(tickets):
    ids = {t["id"]: t for t in tickets}
    needs = {t["id"]: [d for d in t["depends"] if d in ids] for t in tickets}
    unblocks = {t["id"]: [] for t in tickets}
    for tid, deps in needs.items():
        for d in deps:
            unblocks[d].append(tid)
    return ids, needs, unblocks


def steps(tickets):
    """Ticket ids grouped by step: a ticket's step is one more than its latest dependency's."""
    ids, needs, _ = graph_maps(tickets)
    depth = {}

    def walk(tid, stack=()):
        if tid in depth:
            return depth[tid]
        if tid in stack:  # a cycle in the plan; don't loop forever
            return 0
        depth[tid] = 1 + max((walk(d, stack + (tid,)) for d in needs[tid]), default=-1)
        return depth[tid]

    for t in tickets:
        walk(t["id"])
    out = {}
    for t in tickets:
        out.setdefault(depth[t["id"]], []).append(t["id"])
    return [out[k] for k in sorted(out)]


def longest_open_chain(tickets):
    """The longest chain of unfinished tickets (what bounds how long the plan takes)."""
    ids, needs, _ = graph_maps(tickets)
    best = {}

    def walk(tid, stack=()):
        if tid in best:
            return best[tid]
        if tid in stack:
            return (0, [])
        own = 0 if ids[tid]["state"] == "done" else 1
        prev = max((walk(d, stack + (tid,)) for d in needs[tid]), default=(0, []))
        best[tid] = (prev[0] + own, prev[1] + ([tid] if own else []))
        return best[tid]

    return max((walk(t["id"]) for t in tickets), default=(0, []))[1]


def label(t):
    return f"{ICON[t['state']]} {t['id']:<4} {t['title'].replace('`', '')}"


def render_graph(tickets):
    ids, needs, _ = graph_maps(tickets)
    out = ["Dependency graph (PLAN.md)", "",
           "✓ done   ● in review   ◐ in progress   ○ ready   ⊘ blocked", ""]
    width = max(len(label(t)) for t in tickets) + 2
    for n, group in enumerate(steps(tickets), 1):
        out.append(f"Step {n}")
        for tid in group:
            deps = needs[tid]
            arrow = "← " + ", ".join(deps) if deps else ""
            out.append(f"  {label(ids[tid]):<{width}}{arrow}".rstrip())
        out.append("")
    ready = [tid for tid, t in ids.items() if t["state"] == "ready"]
    review = [tid for tid, t in ids.items() if t["state"] == "review"]
    progress = [tid for tid, t in ids.items() if t["state"] == "progress"]
    chain = longest_open_chain(tickets)
    if review:
        out.append("In review:      " + ", ".join(review))
    if progress:
        out.append("In progress:    " + ", ".join(progress))
    out.append("Ready to start: " + (", ".join(ready) or "nothing (everything open is waiting on something)"))
    if chain:
        out.append(f"Longest open chain ({len(chain)}): " + " → ".join(chain))
    return "\n".join(out) + "\n"


def lineage(tickets, tid):
    """Two trees for one ticket: what it needs (recursively) and what it unblocks."""
    ids, needs, unblocks = graph_maps(tickets)

    def tree(root, edges):
        lines, seen = [], set()

        def walk(node, prefix):
            kids = edges[node]
            for i, kid in enumerate(kids):
                last = i == len(kids) - 1
                branch = "└─ " if last else "├─ "
                if kid in seen:
                    lines.append(f"{prefix}{branch}{label(ids[kid])}  (above)")
                    continue
                seen.add(kid)
                lines.append(f"{prefix}{branch}{label(ids[kid])}")
                walk(kid, prefix + ("   " if last else "│  "))

        walk(root, "")
        return lines

    up, down = tree(tid, needs), tree(tid, unblocks)
    out = ["Needs:"] + (up or ["  nothing"])
    out += ["", "Unblocks:"] + (down or ["  nothing"])
    return out


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------

def load():
    text, path = plan_text()
    return add_live(parse(text)), path


def find(tickets, tid):
    tid = tid.upper()
    t = next((t for t in tickets if t["id"] == tid), None)
    if not t:
        sys.exit(f"Ticket {tid} isn't in {PLAN}.")
    return t


def render(t, md, tickets=None):
    body = "\n".join(t["body"])
    tree = "\n".join(lineage(tickets, t["id"])) if tickets else ""
    if md:
        lin = f"\n## Lineage\n\n```text\n{tree}\n```\n" if tree else ""
        return f"# {t['id']} — {t['title']}\n\n> {ICON[t['state']]} {live_summary(t)}\n\n{body}\n{lin}"
    plain = body.replace("**", "").replace("`", "")
    plain = re.sub(r"^- (\w[^:]*):", r"\1:", plain, flags=re.M)
    _, log = review_log(t)
    tail = f"\n{'─' * 60}\nReview log: {log.replace(os.path.expanduser('~'), '~')}\n" if log else ""
    lin = f"{'─' * 60}\n{tree}\n" if tree else ""
    return f"{t['id']} — {t['title']}\n{ICON[t['state']]} {live_summary(t)}\n{'─' * 60}\n{plain}\n{lin}{tail}"


def detect(commit=None):
    if commit:
        body = git("log", "-1", "--format=%B", commit)
        m = re.search(r"^Refs:\s*(T\d+)", body, re.M | re.I)
        if m:
            return m.group(1).upper()
    branch = git("rev-parse", "--abbrev-ref", "HEAD")
    m = re.match(r"^t(\d+)/", branch)
    if m:
        return f"T{m.group(1)}"
    m = re.match(r"^t(\d+)-", os.path.basename(git("rev-parse", "--show-toplevel")))
    if m:
        return f"T{m.group(1)}"
    return None


def main(argv):
    commit = None
    if "--commit" in argv:
        i = argv.index("--commit")
        commit = argv[i + 1] if i + 1 < len(argv) else None
        del argv[i:i + 2]
    cmd = argv[0] if argv else "list"
    if cmd == "detect":
        print(detect(commit) or "none")
    elif cmd == "list":
        tickets, path = load()
        if "--json" in argv:
            for t in tickets:
                t["summary"] = live_summary(t)
                t["icon"] = ICON[t["state"]]
                t["md"] = render(t, md=True, tickets=tickets)
            print(json.dumps({"plan": path, "tickets": tickets}))
        else:
            for t in tickets:
                print(f"{t['id']}\t{ICON[t['state']]} {t['id']:<4} {t['title']}  ({live_summary(t)})")
    elif cmd == "graph":
        tickets, _ = load()
        if len(argv) > 1:
            t = find(tickets, argv[1])
            print(f"{label(t)}\n\n" + "\n".join(lineage(tickets, t["id"])))
        else:
            print(render_graph(tickets), end="")
    elif cmd == "show" and len(argv) > 1:
        tickets, _ = load()
        print(render(find(tickets, argv[1]), md="--md" in argv, tickets=tickets), end="")
    elif cmd == "current":
        tid = detect(commit)
        if not tid:
            sys.exit("No ticket for this branch or commit.")
        tickets, _ = load()
        print(render(find(tickets, tid), md=False, tickets=tickets), end="")
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except BrokenPipeError:
        pass
