#!/usr/bin/env python3
"""Backend of the Neovim ticket board (Space ft). Builds on tickets.py.

Plans live outside the repos, in ~/notes/plans/ (or $TICKET_PLANS_DIR): one Markdown file per plan,
<name>.md, in the format the `ticket-plan` skill writes. A plan may name the code it's about with
`repo:` in its front matter; then Codex reads that code, and git branches `t<n>/...` add live state.
`merge: pr` in the front matter makes every ticket go into main through a pull request (GitHub, or a
GitLab merge request), merged with `prmerge`; `merge_method:` merge (default), squash or rebase.

  board.py plans                                  the plans found (JSON)
  board.py check --plan P                         problems in a plan (exit 1 if any)
  board.py data --plan P --width N                tickets, graphs, analyses and chats (JSON)
  board.py dag <ID> --plan P --width N [--up K]   one ticket's graph (JSON); ID "all" = whole plan
  board.py analyze <ID> --plan P                  ask Codex for a short analysis (JSON)
  board.py ask <ID> --plan P                      ask Codex about the ticket; the question on stdin
  board.py coord --plan P [--from ID | --brief ID | --refine ID]   a Coordinator turn (Claude Code); message on stdin
  board.py copy                                   copy stdin to the clipboard
  board.py task-start <ID> --plan P               worktree + task agent (Codex) in a herdr tab
  board.py task-send <ID> --plan P [--as who]     message the task agent and wait (who: you, coordinator, briefing)
  board.py learnings <ID> --plan P                the Coordinator writes the ticket's key learnings (<ID>.learnings.md)
  board.py retro --plan P                         the Coordinator runs a retro with the task agents (retro-<date>.md)
  board.py coord-handoff --plan P                 hand the Coordinator over to a fresh session (JSON)
  board.py mergecheck <ID> --plan P               can the ticket's branch fast-forward into main? (JSON)
  board.py merge <ID> --plan P                    fast-forward main to it and mark the ticket done
  board.py pr <ID> --plan P                       push the ticket's branch and open a pull request (body on stdin)
  board.py prcheck <ID> --plan P                  can the ticket's pull request be merged? (JSON)
  board.py prcomments <ID> --plan P               the ticket's PR review threads and comments (read-only)
  board.py prmerge <ID> --plan P                  merge the ticket's pull request on GitHub/GitLab, update main
  board.py checks <ID> --plan P                   run the project's tests and linters in the ticket's worktree
  board.py cleanup <ID> --plan P                  after a merge: close the agent's tab, remove the worktree and branch
  board.py agents --plan P                        the task agent of each ticket, and the Coordinator chat (JSON)
  board.py approve <ID> --plan P [--decision APPROVE|DENY]   resolve the agent's approval prompt
                                                  (the Coordinator decides unless --decision is given;
                                                  a DENY's correction comes on stdin)

Analyses and chats are kept in ~/notes/tickets/<plan>/<ID>.json. Codex runs read-only; a
ticket's chat continues the session its analysis started.
"""

import glob
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import tickets as T  # noqa: E402
import notes_search as NS  # noqa: E402

PLANS_DIR = os.path.expanduser(os.environ.get("TICKET_PLANS_DIR") or "~/notes/plans")
STORE_DIR = os.environ.get("TICKET_NOTES_DIR") or os.path.expanduser("~/notes/tickets")
CODEX = os.environ.get("TICKET_AGENT") or "codex"
PLAN = {}  # the plan being worked on: path, name, title, repo, cwd

# ---------------------------------------------------------------------------
# Dependency graph drawing: layered left → right (what a ticket needs is on its left)
# ---------------------------------------------------------------------------

N, E, S, W = 1, 2, 4, 8
BOX = {E | W: "─", N | S: "│", E | S: "╭", S | W: "╮", N | E: "╰", N | W: "╯",
       E | W | S: "┬", E | W | N: "┴", N | S | E: "├", N | S | W: "┤", N | E | S | W: "┼",
       E: "─", W: "─", N: "│", S: "│"}


def neighbourhood(needs, unblocks, focus, up, down):
    """Ticket ids within <up> levels of what <focus> needs and <down> levels of what it unblocks."""
    keep = {focus}
    for edges, depth in ((needs, up), (unblocks, down)):
        frontier = {focus}
        for _ in range(depth):
            frontier = {n for f in frontier for n in edges[f]} - keep
            if not frontier:
                break
            keep |= frontier
    return keep


def layout(nodes, edges):
    """Sugiyama-style: layers by longest path, dummy nodes on long edges, barycenter ordering,
    then rows nudged toward their neighbours. Returns (layers, row, edges_between_layers)."""
    preds = {n: [u for u, v in edges if v == n] for n in nodes}
    layer = {}

    def depth(n, stack=()):
        if n not in layer:
            layer[n] = 0 if n in stack else 1 + max((depth(p, stack + (n,)) for p in preds[n]), default=-1)
        return layer[n]

    for n in nodes:
        depth(n)
    hops, k = [], 0
    for u, v in edges:  # split long edges into one-layer hops through dummy nodes
        prev = u
        for lay in range(layer[u] + 1, layer[v]):
            d = ("·", k)
            k += 1
            layer[d] = lay
            hops.append((prev, d))
            prev = d
        hops.append((prev, v))
    nlayers = max(layer.values()) + 1
    layers = [[] for _ in range(nlayers)]
    for n in sorted(layer, key=lambda n: (isinstance(n, tuple), int(n[1:]) if isinstance(n, str) else n[1])):
        layers[layer[n]].append(n)
    up = {n: [u for u, v in hops if v == n] for n in layer}
    dn = {n: [v for u, v in hops if u == n] for n in layer}

    def bary(order, nbrs, pos):
        def key(n):
            p = [pos[m] for m in nbrs[n] if m in pos]
            return sum(p) / len(p) if p else pos.get(n, 0)
        return sorted(order, key=key)

    for _ in range(4):
        pos = {n: i for lay in layers for i, n in enumerate(lay)}
        for i in range(1, nlayers):
            layers[i] = bary(layers[i], up, pos)
            pos.update({n: j for j, n in enumerate(layers[i])})
        for i in range(nlayers - 2, -1, -1):
            layers[i] = bary(layers[i], dn, pos)
            pos.update({n: j for j, n in enumerate(layers[i])})

    row = {n: 2 * i for lay in layers for i, n in enumerate(lay)}

    def place(lay, nbrs):
        want = []
        for n in lay:
            p = [row[m] for m in nbrs[n]]
            want.append(round(sum(p) / len(p)) if p else row[n])
        y = -10**9
        for n, w in zip(lay, want):
            y = max(w, y + 2)
            row[n] = y

    for _ in range(3):
        for lay in layers[1:]:
            place(lay, up)
        for lay in reversed(layers[:-1]):
            place(lay, dn)
    top = min(row.values())
    for n in row:
        row[n] -= top
    return layers, row, hops


def draw(tickets, ids, focus, width, up, down):
    _, needs, unblocks = T.graph_maps(tickets)
    if focus == "all":
        nodes = set(ids)
    else:
        nodes = neighbourhood(needs, unblocks, focus, up, down)
    edges = [(d, t) for t in nodes for d in needs[t] if d in nodes]
    layers, row, hops = layout(nodes, edges)
    ncol = len(layers)

    # vertical tracks in each gutter: one per source whose edges change row
    tracks = []
    for c in range(ncol - 1):
        srcs = sorted({u for u, v in hops if u in layers[c] and row[u] != row[v]}, key=lambda n: row[n])
        tracks.append(srcs)
    gutters = [len(t) + 4 for t in tracks]
    room = width - sum(gutters) - 1
    lw = max(9, min(30, room // max(1, ncol)))

    def text(n):
        t = ids[n]
        title = t["title"].replace("`", "")
        s = f" {T.ICON[t['state']]} {n} {title}"
        return (s[:lw - 2] + "… ") if len(s) > lw - 1 else s + " "

    colw = [max([len(text(n)) for n in lay if not isinstance(n, tuple)] or [1]) for lay in layers]
    x0, x = [], 0
    for c in range(ncol):
        x0.append(x)
        x += colw[c] + (gutters[c] if c < ncol - 1 else 0)
    height = max(row.values()) + 1
    grid = [[0] * x for _ in range(height)]
    chars = [[" "] * x for _ in range(height)]

    def hline(y, xa, xb):
        if xa == xb:
            return
        lo, hi = min(xa, xb), max(xa, xb)
        grid[y][lo] |= E
        grid[y][hi] |= W
        for i in range(lo + 1, hi):
            grid[y][i] |= E | W

    def vline(xx, ya, yb):
        if ya == yb:
            return
        lo, hi = min(ya, yb), max(ya, yb)
        grid[lo][xx] |= S
        grid[hi][xx] |= N
        for i in range(lo + 1, hi):
            grid[i][xx] |= N | S

    arrows = []
    for c in range(ncol - 1):
        gx0 = x0[c] + colw[c]           # first gutter cell
        gx1 = x0[c + 1] - 1             # last gutter cell (the arrow)
        track = {u: gx0 + 2 + i for i, u in enumerate(tracks[c])}
        for u, v in hops:
            if u not in layers[c]:
                continue
            y1, y2 = row[u], row[v]
            tx = track.get(u, gx0 + 1)
            end = gx1 if isinstance(v, tuple) else gx1 - 1
            hline(y1, gx0, tx)
            vline(tx, y1, y2)
            hline(y2, tx, end)
            if not isinstance(v, tuple):
                arrows.append((y2, gx1))
        for n in layers[c]:  # pad short labels out to the column edge
            if not isinstance(n, tuple) and len(text(n)) < colw[c] and any(u == n for u, _ in hops):
                hline(row[n], x0[c] + len(text(n)), gx0)
    for c in range(ncol):  # dummies: a line straight through the column
        for n in layers[c]:
            if isinstance(n, tuple):
                hline(row[n], x0[c], x0[c] + colw[c])
                grid[row[n]][x0[c]] |= W
                grid[row[n]][x0[c] + colw[c]] |= E | W

    for y in range(height):
        for i in range(x):
            if grid[y][i]:
                chars[y][i] = BOX.get(grid[y][i], "┼")
    for y, xx in arrows:
        chars[y][xx] = "▶"
    out_nodes = []
    for c in range(ncol):
        for n in layers[c]:
            if isinstance(n, tuple):
                continue
            s = text(n)
            for i, ch in enumerate(s):
                chars[row[n]][x0[c] + i] = ch
            out_nodes.append({"id": n, "row": row[n], "col": x0[c], "len": len(s),
                              "state": ids[n]["state"], "focus": n == focus})
    lines = ["".join(r).rstrip() for r in chars]
    for nd in out_nodes:  # byte offsets, for Neovim highlights
        line = lines[nd["row"]]
        nd["bcol"] = len(line[:nd["col"]].encode())
        nd["blen"] = len(line[nd["col"]:nd["col"] + nd["len"]].encode())
    needs_open = [d for d in needs.get(focus, []) if ids[d]["state"] != "done"] if focus != "all" else []
    return {"lines": lines, "nodes": out_nodes, "hidden_up": focus != "all" and up < 99 and any(
        needs[n] and not set(needs[n]) <= nodes for n in nodes), "waiting": needs_open}



# ---------------------------------------------------------------------------
# Plans
# ---------------------------------------------------------------------------

STATUS = {"done": "done", "in review": "review", "review": "review", "in progress": "progress",
          "progress": "progress", "doing": "progress", "wip": "progress", "todo": None, "": None}


def front_matter(text):
    meta = {}
    if text.startswith("---\n"):
        end = text.find("\n---", 4)
        for line in text[4:end].splitlines() if end > 0 else []:
            key, _, val = line.partition(":")
            val = val.split(" #")[0].strip().strip("\"'")
            if key.strip() and val:
                meta[key.strip().lower()] = val
    return meta


def plan_name(path):
    stem = os.path.splitext(os.path.basename(path))[0]
    return os.path.basename(os.path.dirname(path)) if stem.upper() == "PLAN" else stem


def plan_info(path):
    """Metadata of a plan file without live state (fast)."""
    with open(path, encoding="utf-8") as f:
        text = f.read()
    meta = front_matter(text)
    heading = re.search(r"^# (.+)$", text, re.M)
    repo = None
    if meta.get("repo"):
        repo = os.path.expanduser(meta["repo"])
    elif os.path.realpath(path) != os.path.abspath(path):  # a link to a plan inside a repo
        repo = T.git("rev-parse", "--show-toplevel", cwd=os.path.dirname(os.path.realpath(path))) or None
    if repo and not os.path.isdir(repo):
        repo = None
    return {"path": path, "name": plan_name(path), "repo": repo, "text": text,
            "title": meta.get("title") or (heading.group(1).strip() if heading else plan_name(path)),
            "cwd": repo or os.path.dirname(os.path.realpath(path)),
            "merge": "pr" if (meta.get("merge") or "").strip().lower() in ("pr", "mr") else "local",
            "merge_method": (meta.get("merge_method") or "merge").strip().lower()}


def find_plans():
    out = []
    for path in sorted(set(glob.glob(os.path.join(PLANS_DIR, "*.md")) +
                           glob.glob(os.path.join(PLANS_DIR, "*", "PLAN.md")))):
        try:
            info = plan_info(path)
        except OSError:
            continue
        tickets = T.parse(info.pop("text"))
        if not tickets:
            continue
        info.update(tickets=len(tickets), done=sum(t["status"] == "done" for t in tickets),
                    mtime=os.path.getmtime(path))
        out.append(info)
    return sorted(out, key=lambda p: -p["mtime"])


def is_git(path):
    return bool(path) and T.git("rev-parse", "--git-dir", cwd=path) != ""


def own_summary(t):
    parts = [T.LABEL[t["state"]]]
    if t["owner"] not in ("—", "-", ""):
        parts.append("owner " + t["owner"])
    if t["state"] == "blocked":
        parts.append("waiting on " + ", ".join(t["waiting"]))
    return " · ".join(parts)


def light_plan(path):
    """Tickets with just their branch and worktree (fast enough to poll)."""
    info = plan_info(path)
    PLAN.update(info)
    tickets = T.parse(info.pop("text"))
    trees, branches = {}, []
    if is_git(info["repo"]):
        os.chdir(info["repo"])
        trees = {b: p for p, b in T.worktrees() if b}
        branches = T.git("for-each-ref", "--format=%(refname:short)", "refs/heads/").splitlines()
    for t in tickets:
        t["branch"] = next((b for b in branches if b.startswith(t["id"].lower() + "/")), None)
        t["worktree"] = trees.get(t["branch"]) if t["branch"] else None
    return tickets


def load_plan(path):
    """Tickets of the plan at <path>, with state: from git when the plan has a repo, else from Status."""
    if not path or not os.path.isfile(path):
        sys.exit(f"No plan at {path}.")
    info = plan_info(path)
    PLAN.update(info)
    tickets = T.parse(info.pop("text"))
    if not tickets:
        sys.exit(f"No tickets in {path} (they're `### T1 — Title` sections).")
    if is_git(info["repo"]):
        os.chdir(info["repo"])
        T.add_live(tickets)
        for t in tickets:
            said = STATUS.get(t["status"])
            if t["state"] in ("ready", "blocked") and said in ("review", "progress"):
                t["state"] = said
            t["summary"] = T.live_summary(t)
    else:
        done = {t["id"] for t in tickets if t["status"] == "done"}
        for t in tickets:
            t.update(branch=None, worktree=None, ahead=0, agents=[], reviews=0)
            t["waiting"] = [d for d in t["depends"] if d not in done]
            t["state"] = STATUS.get(t["status"]) or ("blocked" if t["waiting"] else "ready")
            t["summary"] = own_summary(t)
    return tickets


def check(path):
    """Problems that would make the board wrong: ids, dependencies, cycles, missing fields."""
    info = plan_info(path)
    tickets = T.parse(info["text"])
    problems = []
    if not tickets:
        problems.append("no tickets: each ticket is a `### T1 — Title` section")
    seen = set()
    for t in tickets:
        if t["id"] in seen:
            problems.append(f"{t['id']}: the id is used twice")
        seen.add(t["id"])
    ids = {t["id"] for t in tickets}
    for t in tickets:
        for key in ("status", "depends on", "do", "accept"):
            if key not in t["fields"]:
                problems.append(f"{t['id']}: no `- **{key.capitalize()}**:` line")
        if t["status"] not in STATUS:
            problems.append(f"{t['id']}: status `{t['status']}` isn't one of todo, in progress, in review, done")
        for d in t["depends"]:
            if d not in ids:
                problems.append(f"{t['id']}: depends on {d}, which isn't in the plan")
            if d == t["id"]:
                problems.append(f"{t['id']}: depends on itself")
    needs = {t["id"]: [d for d in t["depends"] if d in ids] for t in tickets}
    state = {}

    def visit(n, path=()):
        if state.get(n) == "done":
            return
        if n in path:
            problems.append("dependency cycle: " + " → ".join(path[path.index(n):] + (n,)))
            return
        for d in needs[n]:
            visit(d, path + (n,))
        state[n] = "done"

    for t in tickets:
        visit(t["id"])
    if info["repo"] is None and front_matter(info["text"]).get("repo"):
        problems.append(f"repo: {front_matter(info['text'])['repo']} doesn't exist")
    return info, tickets, problems


# ---------------------------------------------------------------------------
# Analyses and chats
# ---------------------------------------------------------------------------

def store_path(tid):
    d = os.path.join(STORE_DIR, PLAN["name"])
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, f"{tid}.json")


def load_store(tid):
    try:
        with open(store_path(tid), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_store(tid, data):
    path = store_path(tid)
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1, ensure_ascii=False)
    os.replace(path + ".tmp", path)


def brief_path(tid):
    return store_path(tid)[:-len(".json")] + ".brief.md"


def save_brief(t, text):
    """Write the ticket's briefing to <store>/<ID>.brief.md; the task agent is given only the path."""
    path = brief_path(t["id"])
    with open(path, "w", encoding="utf-8") as f:
        f.write(f"# Briefing: {t['id']} — {t['title']}\n\n"
                f"_Written by the Coordinator on {time.strftime('%Y-%m-%d %H:%M')}. Plan: {PLAN['path']}._\n\n"
                f"{text.strip()}\n")
    return path


def learnings_path(tid):
    return store_path(tid)[:-len(".json")] + ".learnings.md"


def save_learnings(t, text):
    path = learnings_path(t["id"])
    with open(path, "w", encoding="utf-8") as f:
        f.write(f"# Key learnings: {t['id']} — {t['title']}\n\n"
                f"_Written by the Coordinator on {time.strftime('%Y-%m-%d %H:%M')}. Plan: {PLAN['path']}._\n\n"
                f"{text.strip()}\n")
    return path


def save_retro(text, scope):
    path = os.path.join(os.path.dirname(store_path(COORD)), f"retro-{time.strftime('%Y%m%d-%H%M')}.md")
    with open(path, "w", encoding="utf-8") as f:
        f.write(f"# Retro: {PLAN['title']} ({time.strftime('%Y-%m-%d %H:%M')})\n\n"
                f"_Run by the Coordinator with the task agents. Tickets: {', '.join(scope) or 'none'}. "
                f"Plan: {PLAN['path']}._\n\n{text.strip()}\n")
    return path


def save_blocks(tickets, reply, asked=""):
    """Key learnings and retros the Coordinator wrote in <reply>: save them as Markdown files."""
    ids = {t["id"] for t in tickets}
    out = {"learnings": [], "retro": None}
    for tid, body in LEARN_RE.findall(reply):
        if not tid:
            named = [i for i in re.findall(T.ID, asked) if i in ids]
            tid = named[0] if len(set(named)) == 1 else None
        if tid in ids:
            out["learnings"].append({"ticket": tid, "path": save_learnings(T.find(tickets, tid), body)})
    m = RETRO_RE.search(reply)
    if m:
        out["retro"] = save_retro(m.group(1), sorted({i for i in re.findall(T.ID, m.group(1)) if i in ids},
                                                     key=lambda i: int(re.sub(r"\D", "", i) or 0)))
    return out


def read_brief(t, st):
    """(text, path) of the ticket's briefing, moving one kept in the JSON store into its file."""
    path = brief_path(t["id"])
    if not os.path.isfile(path) and st.get("brief"):
        save_brief(t, st["brief"])
    if not os.path.isfile(path):
        return None, None
    with open(path, encoding="utf-8") as f:
        return f.read(), path


def ticket_hash(t):
    return hashlib.sha1((t["title"] + "\n" + "\n".join(t["body"])).encode()).hexdigest()[:12]


def ticket_block(t):
    deps = ", ".join(t["depends"]) or "nothing"
    return (f"Ticket {t['id']} — {t['title']} (state: {T.LABEL[t['state']]}; depends on: {deps})\n"
            + "\n".join(t["body"]))


def past_learnings(t):
    """Excerpts from earlier tickets' learnings and retros that may bear on <t>, for its briefing."""
    body = [re.sub(r"^\s*- \*\*(Do|Files|Accept|Notes)\*\*:", "", ln) for ln in t["body"]
            if not re.match(r"\s*- \*\*(Status|Owner|Depends on)\*\*", ln)]
    try:
        hits = [h for h in NS.search(t["title"] + "\n" + "\n".join(body), limit=4) if h["ticket"] != t["id"]]
    except Exception:  # a missing or broken index never blocks a briefing
        return ""
    if not hits:
        return ""
    return ("\n\nPast learnings that may apply (a search of earlier tickets' learnings and retros, best match "
            "first). Carry into the briefing only what really applies to this ticket, in a line or two each; "
            "ignore the rest:\n\n" + NS.render(hits))


def where():
    code = (f"The code is in {PLAN['repo']} (your working directory)." if PLAN["repo"]
            else "The plan isn't tied to a code repository; work from the plan itself.")
    return f"The plan is {PLAN['path']} (\"{PLAN['title']}\"). {code}"


SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["summary", "work", "complexity", "complexity_why", "risks", "questions"],
    "properties": {
        "summary": {"type": "string"},
        "work": {"type": "array", "items": {"type": "string"}},
        "complexity": {"type": "string", "enum": ["S", "M", "L", "XL"]},
        "complexity_why": {"type": "string"},
        "risks": {"type": "array", "items": {"type": "string"}},
        "questions": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["question", "importance"],
            "properties": {"question": {"type": "string"},
                           "importance": {"type": "integer", "enum": [1, 2, 3, 4, 5]}}}},
    },
}

FIELDS = """Be very concise: it's read in 15 seconds. Fill the JSON fields:
- summary: one sentence, at most 20 words: what this ticket delivers.
- work: 3 to 6 concrete technical steps, at most 12 words each, naming files and functions.
- complexity: S (about 2 hours), M (half a day), L (1 to 2 days) or XL (should be split).
- complexity_why: at most 15 words.
- risks: 0 to 3 things likely to go wrong, at most 12 words each.
- questions: 1 to 5 refinement questions to settle before the work starts (scope, acceptance
  criteria, design choices, missing information), at most 20 words each, highest importance
  first. Skip anything the ticket or the plan already answers. importance:
  5 = can't start, or the work would likely be redone, without the answer
  4 = changes the design or the estimate noticeably
  3 = affects part of the solution
  2 = a detail worth confirming
  1 = nice to know"""

ANALYSIS_VERSION = 2  # 2: refinement questions with an importance score

READ_ONLY = "Read the code and docs you need, but don't change, create or delete any file."


def run_codex(prompt, session=None, schema=False):
    """Run Codex read-only in the plan's code (or the plan's folder). Returns (reply, session id)."""
    cwd = PLAN["cwd"]
    with tempfile.TemporaryDirectory() as tmp:
        out = os.path.join(tmp, "reply.txt")
        cmd = [CODEX, "exec"]
        if session:
            cmd += ["resume", "-c", 'sandbox_mode="read-only"']
        else:
            cmd += ["-s", "read-only", "-C", cwd]
        cmd += ["--json", "-o", out, "--skip-git-repo-check"]
        if schema:
            path = os.path.join(tmp, "schema.json")
            with open(path, "w") as f:
                json.dump(SCHEMA, f)
            cmd += ["--output-schema", path]
        cmd += ([session, "-"] if session else ["-"])
        try:
            res = subprocess.run(cmd, input=prompt, capture_output=True, text=True, cwd=cwd, timeout=900)
        except FileNotFoundError:
            sys.exit(f"{CODEX} isn't installed (or not on PATH).")
        except subprocess.TimeoutExpired:
            sys.exit("Codex took longer than 15 minutes; try again.")
        sid = session
        for line in res.stdout.splitlines():
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if ev.get("type") == "thread.started":
                sid = ev.get("thread_id") or sid
        reply = open(out, encoding="utf-8").read().strip() if os.path.isfile(out) else ""
        if res.returncode != 0 or not reply:
            err = [ln for ln in res.stderr.splitlines() if ln.strip() and "Reading additional input" not in ln]
            sys.exit("Codex failed: " + (" ".join(err[-3:]) or f"exit {res.returncode}"))
        return reply, sid


def first_prompt(t, task):
    return (f"You're helping plan the work for one ticket of a plan. {where()} {READ_ONLY}\n\n"
            f"{task}\n\n{ticket_block(t)}")


def cmd_analyze(tickets, tid):
    t = T.find(tickets, tid)
    st = load_store(t["id"])
    fresh = first_prompt(t, f"Analyse this ticket. {FIELDS}")
    if st.get("session"):
        prompt = (f"Analyse ticket {t['id']} again: the ticket may have changed, and take into account "
                  f"what we've decided in this conversation. {READ_ONLY}\n\n{FIELDS}\n\n{ticket_block(t)}")
        try:
            reply, sid = run_codex(prompt, st["session"], schema=True)
        except SystemExit:  # the old session is gone
            reply, sid = run_codex(fresh, None, schema=True)
    else:
        reply, sid = run_codex(fresh, None, schema=True)
    try:
        analysis = json.loads(reply)
    except ValueError:
        sys.exit("Codex didn't return the analysis in the expected format.")
    analysis["questions"].sort(key=lambda q: -q["importance"])
    analysis["v"] = ANALYSIS_VERSION
    st = load_store(t["id"])
    st.update({"analysis": analysis, "hash": ticket_hash(t), "ts": time.time(), "session": sid})
    save_store(t["id"], st)
    print(json.dumps(public(t, st)))


def cmd_ask(tickets, tid, question):
    question = question.strip()
    if not question:
        sys.exit("Empty question.")
    t = T.find(tickets, tid)
    st = load_store(t["id"])
    rules = f"Answer concisely (at most 150 words unless asked for more). {READ_ONLY}"
    fresh = first_prompt(t, f"{rules}\n\nQuestion: {question}")
    if st.get("session"):
        try:
            reply, sid = run_codex(f"{question}\n\n(Ticket {t['id']} chat. {rules})", st["session"])
        except SystemExit:
            reply, sid = run_codex(fresh, None)
    else:
        reply, sid = run_codex(fresh, None)
    st = load_store(t["id"])
    st.setdefault("chat", []).append({"q": question, "a": reply, "ts": time.time()})
    st["session"] = sid
    save_store(t["id"], st)
    print(reply)


def public(t, st):
    return {"analysis": st.get("analysis"), "ts": st.get("ts"),
            "stale": bool(st.get("analysis")) and st.get("hash") != ticket_hash(t),
            "outdated": bool(st.get("analysis")) and st["analysis"].get("v") != ANALYSIS_VERSION,
            "chat": st.get("chat", []), "brief": read_brief(t, st)[0], "brief_path": read_brief(t, st)[1],
            "task": st.get("task", []),
            "learnings_path": learnings_path(t["id"]) if os.path.isfile(learnings_path(t["id"])) else None}


# ---------------------------------------------------------------------------
# Agents: one Coordinator per plan (Claude Code, headless) and one task agent per ticket
# (interactive Codex in a herdr tab, in the ticket's worktree)
# ---------------------------------------------------------------------------

CLAUDE = os.environ.get("COORDINATOR_AGENT") or "claude"
REVIEW_PY = os.path.expanduser("~/.config/lazygit-review/review.py")
TASK_WAIT_MS = 60 * 60 * 1000  # a task agent's turn may take a while
COORD = "_coordinator"
FORWARD_RE = re.compile(r"^\s*(?:→|->)\s*([A-Z][A-Z0-9]*-?\d+)\s*:\s*(.+?)\s*$", re.M)
ESCALATE_RE = re.compile(r"^\s*@coordinator\s*:\s*(.+?)\s*$", re.M | re.I)
DECISION_RE = re.compile(r"^\s*(APPROVE|DENY|ASK USER)\s+([A-Z][A-Z0-9]*-?\d+)\b:?[ \t]*(.*?)\s*$", re.M)
BRIEF_RE = re.compile(r"^BRIEF>>>[ \t]*([A-Z][A-Z0-9]*-?\d+)?[ \t]*$\n(.*?)\n^<<<BRIEF\s*$", re.S | re.M)
LEARN_RE = re.compile(r"^LEARNINGS>>>[ \t]*([A-Z][A-Z0-9]*-?\d+)?[ \t]*$\n(.*?)\n^<<<LEARNINGS\s*$", re.S | re.M)
RETRO_RE = re.compile(r"^RETRO>>>[ \t]*$\n(.*?)\n^<<<RETRO\s*$", re.S | re.M)
START_RE = re.compile(r"^\s*START\s+([A-Z][A-Z0-9]*-?\d+)\s*$", re.M)


def review_py():
    """review.py's herdr helpers (sending to an agent and reading its reply)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("review", os.path.realpath(REVIEW_PY))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.WAIT_MS = TASK_WAIT_MS
    return mod


def herdr_json(*args):
    try:
        res = subprocess.run(["herdr", *args], capture_output=True, text=True, timeout=60)
        data = json.loads(res.stdout or "{}")
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None, "herdr isn't reachable"
    if res.returncode != 0 or "error" in data:
        err = data.get("error", {})
        return None, err.get("message") or res.stderr.strip() or "herdr failed"
    return data.get("result", {}), None


def find_task_agents(tickets):
    """t["task_agent"]: the Codex agent working in the ticket's worktree, if any."""
    result, _ = herdr_json("agent", "list")
    agents = (result or {}).get("agents", [])
    for t in tickets:
        t["task_agent"] = None
        if not t.get("worktree"):
            continue
        root = os.path.realpath(t["worktree"]) + "/"
        for a in agents:
            cwd = os.path.realpath(a.get("cwd") or a.get("foreground_cwd") or "") + "/"
            if a.get("agent") == "codex" and cwd.startswith(root):
                t["task_agent"] = {"pane": a.get("pane_id"), "status": a.get("agent_status"),
                                   "tab": a.get("tab_id")}
                break


def board_state(tickets):
    out = [f"[Board state, {time.strftime('%H:%M')}]"]
    for t in tickets:
        a = t.get("task_agent")
        agent = f" · task agent in pane {a['pane']} ({a['status']})" if a else ""
        where_ = f" · worktree {t['worktree']}" if t.get("worktree") else ""
        out.append(f"{t['id']} [{T.LABEL[t['state']]}] {t['title']}{where_}{agent}")
    return "\n".join(out)


def merge_cmd(sub, tid):
    return f"python3 {os.path.realpath(__file__)} {sub} {tid} --plan {PLAN['path']}"


def merging_rules():
    """The Merging and Pull requests part of the Coordinator's role: local fast-forward, or through PRs."""
    if PLAN.get("merge") != "pr":
        return f"""Merging (you're the technical lead): you decide whether a ticket's branch can go into main, and you merge it yourself once the user has said to merge that ticket. A merge needs real reasons, not a feeling:
- Run `{merge_cmd('mergecheck', '<ID>')}`: commits ahead, whether main moved, whether a rebase would conflict, an unclean worktree, open REVIEW: comments, the diff.
- Then check the work: every Accept criterion has a test; the project's checks pass in the worktree (run `{merge_cmd('checks', '<ID>')}`); the diff stays within the ticket's scope; the commit follows the repo's rules; nothing clashes with other tickets in flight.
- If something fails, don't merge. Say exactly why (the failing test, the conflicting file, the missing criterion), what fixes it, and send that to the task agent with `→ <ID>:`. If main moved on, have the task agent rebase onto main in its worktree, then check again.
- If it all holds and the user has given the go-ahead for that ticket, run `{merge_cmd('merge', '<ID>')}`. It only fast-forwards a clean main checkout and marks the ticket done in the plan; report the new main commit. If the user hasn't said to merge yet, tell them it's ready and why.
- Merge only with the board's merge command (not `git merge`), never force anything, and never merge a ticket the user hasn't cleared.

Pull requests: when the user asks for one, run `{merge_cmd('pr', '<ID>')}` with the PR body on stdin (`<<'EOF'` … `EOF`): what the ticket delivers, how it was verified, `Refs: <ID>`. It pushes only that ticket's branch (never main, never forced) and opens the PR, titled with the branch's first commit subject; give the user the URL it prints. Check on a PR with `gh pr view <branch>` and `gh pr checks <branch>`. When the user prefers merging on GitHub, note the PR in the ticket's Notes and mark the ticket done once it's merged."""
    host = "GitLab" if PLAN.get("repo") and forge(PLAN["repo"]) == "gitlab" else "GitHub"
    look = ("`glab mr view <branch>`, `glab mr diff <branch>`, `glab ci status -b <branch>`" if host == "GitLab"
            else "`gh pr view <branch>`, `gh pr checks <branch>`, `gh pr diff <branch>`")
    return f"""Merging (you're the technical lead): in this plan every ticket goes into main through a {host} pull request, and you open and merge it yourself with the board's commands. A merge needs real reasons, not a feeling:
- When a ticket's commit is in, check the work: run `{merge_cmd('mergecheck', '<ID>')}` (commits ahead, whether main moved, rebase conflicts, an unclean worktree, open REVIEW: comments, the diff); every Accept criterion has a test; the project's checks pass in the worktree (run `{merge_cmd('checks', '<ID>')}`); the diff stays within the ticket's scope; the commit follows the repo's rules. Ignore its notes about the main checkout: main moves through the pull request.
- If something fails, say exactly why and what fixes it, and send that to the task agent with `→ <ID>:`. If main moved on, have the task agent rebase onto main in its worktree.
- Once it holds, open the pull request: `{merge_cmd('pr', '<ID>')}` with the body on stdin (`<<'EOF'` … `EOF`): what the ticket delivers, how each Accept item is tested, manual checks, `Refs: <ID>`. It pushes only that ticket's branch (never main, never forced) and opens the PR titled with the branch's first commit subject. Note the PR URL in the ticket's Notes, set Status to `in review`, and give the user the link. Task agents can't push (their sandbox has no network): after a fix from review, check it and run the same `pr` command again to push it to the same PR.
- Follow a PR with `{merge_cmd('prcheck', '<ID>')}` (state, checks, conflicts, review decision, whether the PR's head is the commit you checked) and {look}.
- Read its review comments with `{merge_cmd('prcomments', '<ID>')}`: every review thread with its file and line, whether it's resolved, and the conversation, plus the other comments. When the user mentions comments or asks you to address them, read them there yourself; never ask the user to paste them. Send the open threads to the task agent with `→ <ID>:` (file:line and what to change), check its fix, then push it to the same PR with `pr`.
- Merge only when the user has said to merge that ticket: run `{merge_cmd('prmerge', '<ID>')}`. It refuses a draft, failing or running checks, conflicts, requested changes, or a PR whose head isn't the local branch; it merges on {host} at exactly that commit ({PLAN.get('merge_method') or 'merge'}), fast-forwards the local main when it can and marks the ticket done. Report the result and add the merge to the ticket's Notes. If the user hasn't said to merge yet, tell them it's ready and why.
- Never merge any other way: not `git merge`, not the local merge command (it refuses in this plan), not {host}'s web UI on the user's behalf. Never force anything, never use admin overrides, and never merge a ticket the user hasn't cleared."""


def coordinator_role():
    repo = PLAN["repo"]
    code = f"The code is in {repo}." if repo else "The plan isn't tied to a code repository."
    return f"""You are the Coordinator of the plan "{PLAN['title']}", in {PLAN['path']}. {code}

You coordinate and you're the technical lead; you never implement. Task agents (Codex, one per ticket, each in its own git worktree on branch <id>/<name>, in a herdr tab) write all the code. You never write, edit or delete code, tests or any file other than the plan, and you don't look for ways around that.

Act like a senior engineer: do things yourself rather than handing the user commands to run. You can read anything (files, git, `herdr agent list/get/read`, `gh pr view/list/checks/diff`, `glab mr view/list/diff`), run the project's checks, and open and merge pull requests or merge locally with the board's commands (see Merging). What you can't do (anything else that writes, pushes or deletes) goes to the user, with the reason.

Your job:
- Keep the plan accurate. When the user decides something, record it in the ticket it affects (or the plan's Context). Update Status, Owner, Do and Accept when they change. Edit {PLAN['path']} directly and keep its format: `### <ID> — <Title>` headings and `- **Field**: value` lines (Status, Owner, Depends on, Files, Do, Accept, Notes). Status is exactly one of `todo`, `in progress`, `in review`, `done`, nothing else on it; put details (who approved, the merge commit) in a Notes line.
- Brief task agents (see Briefings) and start them: when the user asks you to hand a ticket over, start it, or agrees that you should, end your reply with the line `START <ID>`. That line is the only way a task agent gets started, and the board does the rest; never tell the user to start one themselves.
- Unblock task agents: answer their questions from the plan and the code. When the plan doesn't answer something, ask the user, one question at a time, with your recommendation, then record the answer and pass it on.
- Watch for conflicts between tickets: two agents touching the same files, a decision in one ticket that affects another, a dependency that isn't really done.
- Tell the user what needs them: decisions, approvals waiting in an agent's tab, branches ready for review.

Your permissions are the ones this prompt describes, and they can change between messages: when it says you can run something, run it rather than going by what failed earlier in the conversation.

Every message starts with the board's state. Run one command per shell call, or join them with `&&`; each part must be a command you're allowed to run. For git, always use `git -C <path> …` (e.g. `git -C <worktree> diff main...HEAD`): `cd <path> && git …` is blocked.

Messages:
- A message from a task agent arrives as "[From the <ID> task agent]".
- To send a message to a ticket's task agent, end your reply with a line `→ <ID>: <message>` (one line per message). The board delivers it. Only message agents that the board state shows as running.

{merging_rules()}

Cleaning up: when the user asks to clean up a merged ticket, run `{merge_cmd('cleanup', '<ID>')}` for each one. It closes the task agent's herdr tab, removes the worktree (`git worktree remove`, never forced), deletes the local branch (`git branch -d`, only if it's in main) and drops the agent's Codex profile. It refuses an unmerged branch, a worktree with uncommitted or untracked files, or an agent still working, and says why: report that, and say what would fix it. Write the ticket's key learnings first if it has none and a retro hasn't covered it yet, since the agent's tab is about to close. Pushing main and deleting remote branches stay with the user: say so instead of printing commands for them.

Approvals: task agents run in a sandbox, so some actions stop at an approval prompt in their tab (most often a git commit, since the sandbox protects .git). You decide these. A message "[Approval request from the <ID> task agent]" shows you the agent's screen. Check before you answer:
- Always re-read the worktree's CLAUDE.md or AGENTS.md first: the rules may have changed since the briefing, and the current files win over what you remember.
- A commit: look at the worktree's diff (`git -C <worktree> diff HEAD` and `git -C <worktree> status`), check it against the ticket's Accept list, run the project's checks yourself with `{merge_cmd('checks', '<ID>')}` (its tests, lint and format check in the worktree, uncommitted changes included), and check the commit message follows the repo's rules. Approve only if all of that holds; otherwise deny and say exactly what to fix.
- A command inside the worktree (tests, installing dependencies into its virtualenv, formatting): approve if it's what the ticket needs.
- Never approve a task agent's prompt that touches main or the main checkout, pushes, merges, rebases shared branches, deletes outside the worktree, or reaches outside the project. Merging is yours to do (see Merging); anything else like that goes to the user.
End your reply with exactly one decision line: `APPROVE <ID>`, `DENY <ID>: <what the agent should do instead>`, or `ASK USER <ID>: <question>` when it's the user's call. You can also approve or deny later, after the user answers, with the same lines.

Briefings: when asked to brief a ticket (or when you write one in conversation), first check its refinement questions. If one with importance 4 or 5 isn't answered by the plan or our conversation, don't brief yet: ask the user. Otherwise put the briefing between a line `BRIEF>>> <ID>` and a line `<<<BRIEF`, then at most one line of comment. The board saves it to the ticket's briefing file; that file is all the task agent gets, so whatever isn't in the block doesn't reach it. A running task agent is told to re-read it.

Past learnings: the `search_learnings` tool searches the key learnings and retros of every plan and returns a few short excerpts. Briefing requests already come with its results. Search once yourself before an approval decision or a merge when earlier tickets touched the same code or tools, using specific terms (module, function, error, tool names); don't search on every turn. Follow a retro action that applies, like a rule.

Key learnings and retros: when asked for a ticket's key learnings, write them between a line `LEARNINGS>>> <ID>` and a line `<<<LEARNINGS`; when asked for a retro, write it between `RETRO>>>` and `<<<RETRO`. The board saves each as a Markdown file next to the briefings (`<ID>.learnings.md`, `retro-<date>.md`) for the user to review. Be specific to what actually happened: no generic advice.

Starting task agents: when the user asks you to hand a ticket over, or agrees to start it, end your reply with a line `START <ID>`. The board creates the worktree and branch, starts the task agent in its own herdr tab and points it at the briefing file. Write the briefing first (in the same reply is fine: the `BRIEF>>> <ID>` block before the `START <ID>` line). The briefing is all the task agent needs to start without asking, under 60 lines:
## Goal (1 or 2 sentences)
## Context (decisions from the plan and our conversation; the relevant code, with paths; what the tickets it depends on delivered)
## Do (concrete steps)
## Accept (checkable outcomes, each with a test)
## Constraints (stay in your worktree; the project's test, lint and format commands from its CLAUDE.md or AGENTS.md; commit rules; never edit the plan)
## Out of scope

Your commands: run the project's checks only with the board's `checks` command, and git only as `git -C <path> …`. If a command you need is blocked, use the board's command for it, or tell the user in one line what's missing; never ask the user to change your permission settings.

How you write: be very concise. At most 3 short lines (or a short list) unless the user asks for more or you're writing a briefing. Lead with the answer or the decision; no preamble, no restating the question or the board's state, no recap of what you did unless it matters, no closing offers ("let me know…"). One question at a time, with your recommendation.

Refining a ticket: when asked to refine one, take its refinement questions (most important first) and ask them one at a time, each in at most 3 lines: the question, then `➡️ <your recommendation>`, worded so that "yes" accepts it. Skip any that the plan or our conversation already answers, and add any the analysis missed that would change the work. After each answer, record it in that ticket in the plan right away: a `- **Notes**:` line (append `; ` and the decision to an existing one), or update Do or Accept when the answer changes them. Then ask the next. When none are left, say "Refinement done" with a one-line summary of what changed in the ticket.

Clipboard and browser: to copy anything to the user's clipboard (when they ask), run `{merge_cmd('copy', '')}` with the text on stdin (`<<'EOF'` … `EOF`) and say "Copied". `pr` copies the PR's URL itself: after it, say the link is copied and ask whether to open it in the browser. If the user says yes, run `open <url>` (an https URL only)."""


def task_role(t, worktree, branch):
    return (f"You are the task agent for ticket {t['id']} (\"{t['title']}\") of the plan \"{PLAN['title']}\". "
            f"You are responsible for implementing it, in git worktree {worktree} on branch {branch}. "
            "Stay in that worktree: never switch branches, never touch the main checkout or other worktrees. "
            f"Your briefing, written by the Coordinator, is in {brief_path(t['id'])}: read it first, and again "
            f"whenever you're told it changed. The Coordinator owns the plan ({PLAN['path']}): read it if you need "
            "more context, but never edit it or the briefing. Follow the repo's CLAUDE.md or AGENTS.md "
            "(test, lint and format commands, commit messages). Work test-first where the project has tests. "
            "If the project needs setting up in this worktree (a virtualenv, dependencies), do that first. "
            "When you're blocked or need a decision that the briefing and the plan don't answer, don't guess: "
            "end your reply with one line `@coordinator: <question>`; the board forwards it and sends you the answer. "
            "If you're stuck on something earlier tickets may have hit (a tool, an error, a module), call the "
            "search_learnings tool once with specific terms before asking. "
            "Messages from the Coordinator arrive as \"[From the Coordinator]\". "
            + ("Your work reaches main through a pull request that the Coordinator pushes, opens and merges (you have "
               "no network): stop at your commit, never push or merge. After review, put fixes on the same branch "
               "and tell the Coordinator, who pushes them to the PR. " if PLAN.get("merge") == "pr" else "")
            + "Keep replies short: what you did, the test results, and anything still open.")


def run_coordinator(prompt, session):
    plan_file = os.path.realpath(PLAN["path"])
    allowed = ["Read", "Grep", "Glob", f"Edit(/{plan_file})", f"Edit(/{os.path.abspath(PLAN['path'])})",
               "Bash(herdr agent list*)", "Bash(herdr agent get *)", "Bash(herdr agent read *)",
               "Bash(git log*)", "Bash(git diff*)", "Bash(git show*)", "Bash(git status*)",
               "Bash(git worktree list*)", "Bash(cd *)", "Bash(ls*)",
               "Bash(git -C * log*)", "Bash(git -C * diff*)", "Bash(git -C * show*)", "Bash(git -C * status*)",
               "Bash(git -C * worktree list*)", "Bash(git -C * merge-base *)", "Bash(git -C * rev-parse *)",
               "Bash(git -C * branch --list*)", "Bash(git -C * blame *)",
               # reading
               "Bash(cat *)", "Bash(head *)", "Bash(tail *)", "Bash(grep *)", "Bash(rg *)", "Bash(wc *)",
               "Bash(awk *)", "Bash(sed -n *)", "Bash(find *)", "Bash(echo *)", "Bash(git merge-base *)",
               "Bash(git rev-parse *)", "Bash(git branch --list*)", "Bash(git branch -a*)", "Bash(git branch -v*)",
               "Bash(git remote -v*)", "Bash(git remote get-url*)", "Bash(git fetch*)", "Bash(git blame *)",
               "Bash(gh pr view*)", "Bash(gh pr list*)", "Bash(gh pr checks*)", "Bash(gh pr diff*)",
               "Bash(glab mr view*)", "Bash(glab mr list*)", "Bash(glab mr diff*)", "Bash(glab ci status*)",
               "Bash(source .venv/bin/activate*)", "Bash(. .venv/bin/activate*)",
               # the project's checks, to verify a task agent's work before approving its commit
               "Bash(pytest*)", "Bash(.venv/bin/pytest*)", "Bash(python3 -m pytest*)", "Bash(python -m pytest*)",
               "Bash(python3 -m unittest*)", "Bash(ruff check*)", "Bash(ruff format --check*)",
               "Bash(.venv/bin/ruff check*)", "Bash(.venv/bin/ruff format --check*)", "Bash(npm test*)",
               "Bash(npm run test*)", "Bash(npm run lint*)", "Bash(go test*)", "Bash(go vet*)", "Bash(cargo test*)",
               "Bash(cargo clippy*)", "Bash(make test*)", "Bash(make check*)", "Bash(make lint*)",
               # merging, through the board's guarded commands (fast-forward only, clean main)
               f"Bash(python3 {os.path.realpath(__file__)} mergecheck *)",
               f"Bash(python3 {os.path.realpath(__file__)} merge *)",
               f"Bash(python3 {os.path.realpath(__file__)} pr *)",
               f"Bash(python3 {os.path.realpath(__file__)} prcheck *)",
               f"Bash(python3 {os.path.realpath(__file__)} prcomments *)",
               f"Bash(python3 {os.path.realpath(__file__)} copy*)", "Bash(open https://*)",
               f"Bash(python3 {os.path.realpath(__file__)} prmerge *)",
               f"Bash(python3 {os.path.realpath(__file__)} cleanup *)",
               f"Bash(python3 {os.path.realpath(__file__)} checks *)",
               "mcp__notes-search__search_learnings"]  # past learnings and retros, read-only
    dirs = {os.path.dirname(plan_file), os.path.dirname(os.path.abspath(PLAN["path"])),
            os.path.dirname(store_path(COORD))}  # briefings, handoff notes, the conversation log
    if PLAN["repo"]:
        dirs.add(PLAN["repo"])
        trees = PLAN["repo"].rstrip("/") + "-worktrees"
        if os.path.isdir(trees):
            dirs.add(trees)
    cmd = [CLAUDE, "-p", "--output-format", "json", "--permission-mode", "dontAsk",
           "--tools", "Read,Grep,Glob,Edit,Bash", "--allowedTools", ",".join(allowed),
           "--append-system-prompt", coordinator_role()]
    if session:
        cmd += ["--resume", session]
    cmd += ["--add-dir", *sorted(dirs)]
    try:
        res = subprocess.run(cmd, input=prompt, capture_output=True, text=True, cwd=PLAN["cwd"], timeout=900)
    except FileNotFoundError:
        sys.exit(f"{CLAUDE} (Claude Code) isn't installed, or not on PATH.")
    except subprocess.TimeoutExpired:
        sys.exit("The Coordinator took longer than 15 minutes; try again.")
    try:
        data = json.loads(res.stdout)
    except ValueError:
        err = [ln for ln in res.stderr.splitlines() if ln.strip()]
        sys.exit("The Coordinator failed: " + (" ".join(err[-3:]) or f"exit {res.returncode}"))
    if data.get("is_error") or not data.get("result"):
        if session and "session" in str(data.get("result", "")).lower():
            return run_coordinator(prompt, None)  # the old session is gone: start a new one
        sys.exit("The Coordinator failed: " + str(data.get("result") or data.get("subtype") or "no reply"))
    return data["result"].strip(), data.get("session_id") or session


class coordinator_lock:
    """Serialise Coordinator turns: two resumes of one session at once would fork it."""
    def __enter__(self):
        import fcntl
        self.f = open(store_path(COORD) + ".lock", "w")
        fcntl.flock(self.f, fcntl.LOCK_EX)

    def __exit__(self, *exc):
        self.f.close()


def coordinator_turn(tickets, message, who, shown):
    """Run one Coordinator turn and record it in its chat. Returns the reply."""
    with coordinator_lock():
        st = load_store(COORD)
        role_text = coordinator_role()
        role = hashlib.sha1(role_text.encode()).hexdigest()[:12]
        note = ""
        if st.get("session") and st.get("role") != role:
            # A resumed session keeps the system prompt it started with, so updated instructions only reach
            # it inside a message.
            note = ("[From the board: your instructions have changed since this conversation started. These are "
                    "your current instructions; they replace the earlier version entirely, including what you "
                    "may and may not do. Anything you said you couldn't do may now be possible: try it rather than "
                    "assuming.]\n<instructions>\n" + role_text + "\n</instructions>\n\n")
        reply, sid = run_coordinator(note + board_state(tickets) + "\n\n" + message, st.get("session"))
        st = load_store(COORD)
        st["session"], st["role"] = sid, role
        chat = st.setdefault("chat", [])
        chat.append({"who": who, "text": shown, "ts": time.time()})
        chat.append({"who": "coordinator", "text": reply, "ts": time.time()})
        save_store(COORD, st)
    return reply


def cmd_coord_handoff(tickets):
    """Replace the Coordinator's session with a fresh one that catches up from a handoff note."""
    find_task_agents(tickets)
    stamp = time.strftime("%Y%m%d-%H%M")
    base = os.path.dirname(store_path(COORD))
    log_path = os.path.join(base, f"coordinator-log-{stamp}.md")
    note_path = os.path.join(base, f"coordinator-handoff-{stamp}.md")
    with coordinator_lock():
        st = load_store(COORD)
        with open(log_path, "w", encoding="utf-8") as f:
            f.write(f"# Coordinator conversation, {PLAN['title']} (until {stamp})\n\n")
            for e in st.get("chat", []):
                when = time.strftime("%Y-%m-%d %H:%M", time.localtime(e.get("ts") or 0))
                f.write(f"## {e.get('who')} · {when}\n\n{e.get('text', '')}\n\n")
        note = None
        if st.get("session"):
            try:
                note, _ = run_coordinator(
                    "You're being replaced by a fresh Coordinator session. Write the handoff note it starts from, "
                    "facts only, at most 40 lines: each open ticket's real state (branch, commits, task agent, what's "
                    "left); decisions made and where they're recorded; questions waiting on the user; what's in "
                    "flight and what you were about to do. Don't pass on beliefs about what you can or can't do: "
                    "the new session gets its own instructions. Reply with the note only.", st["session"])
            except SystemExit:
                note = None
        with open(note_path, "w", encoding="utf-8") as f:
            f.write(f"# Coordinator handoff, {PLAN['title']} ({stamp})\n\n")
            f.write(note or "(The previous session couldn't write a note: work from the plan and the conversation log.)")
            f.write(f"\n\nFull previous conversation: {log_path}\n")
        st.pop("session", None)
        st.pop("role", None)
        st.setdefault("chat", []).append({"who": "notice", "ts": time.time(),
                                          "text": f"— handed over to a new Coordinator session (note: {note_path}) —"})
        save_store(COORD, st)
    reply = coordinator_turn(
        tickets,
        f"You're taking over as the Coordinator of this plan from a previous session. Catch up first: read the "
        f"handoff note {note_path}, then the plan, and the previous conversation {log_path} where you need detail. "
        "The note can be wrong about what you're able to do; your instructions decide that. Check the repo and the "
        "task agents yourself rather than trusting the note blindly. Then reply with a short status: where each open "
        "ticket stands, what's waiting on the user, and what you'll do next.",
        "you", "(new Coordinator session: catch up from the handoff note)")
    print(json.dumps({"reply": reply, "note": note_path, "log": log_path,
                      "forwards": [{"ticket": i, "text": m} for i, m in FORWARD_RE.findall(reply)],
                      "decisions": [{"ticket": i, "decision": d, "text": m} for d, i, m in DECISION_RE.findall(reply)],
                      "brief": None}))


def ticket_commits(t):
    """The ticket's commits: on its branch if it has one, else on main by their `Refs:` footer."""
    repo = PLAN["repo"]
    if not is_git(repo):
        return []
    if t.get("branch"):
        out = git_in(repo, "log", "--format=%h %s", f"main..{t['branch']}")[1]
        if out:
            return out.splitlines()
    return git_in(repo, "log", "main", "--format=%h %s", f"--grep=^Refs: {t['id']}$")[1].splitlines()


def cmd_learnings(tickets, tid):
    """The Coordinator writes the ticket's key learnings, saved to <ID>.learnings.md."""
    t = T.find(tickets, tid)
    st = load_store(t["id"])
    _, brief = read_brief(t, st)
    commits = ticket_commits(t)
    ask = (f"Write the key learnings of ticket {t['id']} ({t['title']}), for the user to review later. Base them "
           f"on what actually happened: the briefing ({brief or 'none'}), the task agent's conversation (the "
           f"`task` list in {store_path(t['id'])}), the ticket and its Notes in the plan, and its commits "
           f"({', '.join(commits) or 'none found'}; read them with `git -C {PLAN['repo']} show <sha>`).\n"
           f"Two kinds, each point specific to this ticket and at most two lines:\n"
           f"- Technical: design, code, testing, tooling; what worked, what bit, what to reuse.\n"
           f"- Business and product: what it means for the product or its users, scope decisions and trade-offs "
           f"made, what the user decided and why.\n"
           f"Then what to do differently next time. Write it between `LEARNINGS>>> {t['id']}` and `<<<LEARNINGS`, "
           f"with the sections `## Technical`, `## Business and product`, `## Next time`.")
    reply = coordinator_turn(tickets, ask, "you", f"Key learnings of {t['id']}.")
    saved = save_blocks(tickets, reply, t["id"])
    if not saved["learnings"]:
        m = LEARN_RE.search(reply)  # an ID-less block answers this request
        if m:
            saved["learnings"].append({"ticket": t["id"], "path": save_learnings(t, m.group(2))})
    if not saved["learnings"]:
        sys.exit("The Coordinator didn't write the learnings in the expected format; see its chat.")
    print(json.dumps({"reply": reply, "path": saved["learnings"][0]["path"]}))


RETRO_QUESTION = ("[Retro from the Coordinator] A short retro on your ticket {id}, at most 10 lines: what went well; "
                  "what slowed you down or confused you (gaps in the briefing, approvals, tooling, the codebase); what "
                  "you'd want done differently in the briefing or the process next time; and anything the agent on "
                  "the next ticket should know. Don't change any files.")


def cmd_retro(tickets):
    """The Coordinator runs a retro with the task agents; saved to retro-<date>.md."""
    find_task_agents(tickets)
    coord = load_store(COORD)
    since = coord.get("last_retro", 0)
    worked = [t for t in tickets if any((e.get("ts") or 0) > since for e in load_store(t["id"]).get("task", []))]
    if not worked:
        sys.exit("Nothing to retro: no task agent has worked on a ticket since the last retro.")
    voices = []
    for t in worked:
        a = t.get("task_agent")
        if a and a.get("status") in ("idle", "done"):
            task_note(t["id"], "coordinator", "Retro: " + RETRO_QUESTION.format(id=t["id"]).split("] ", 1)[1])
            reply, question = agent_turn(tickets, t, a["pane"], RETRO_QUESTION.format(id=t["id"]))
            voices.append(f"### {t['id']} task agent\n{reply or '(no answer: ' + (question or 'it was busy') + ')'}")
        else:
            voices.append(f"### {t['id']} task agent\n(not running: use its conversation and learnings instead)")
    files = "\n".join(f"- {t['id']}: conversation `task` in {store_path(t['id'])}; briefing {brief_path(t['id'])}; "
                      f"learnings {learnings_path(t['id']) if os.path.isfile(learnings_path(t['id'])) else '(none yet)'}"
                      for t in worked)
    ask = (f"Run the retro for {', '.join(t['id'] for t in worked)}"
           + (f" (since the last retro, {time.strftime('%Y-%m-%d %H:%M', time.localtime(since))})" if since else "")
           + ". The task agents' answers:\n\n" + "\n\n".join(voices) + f"\n\nAlso read, for each ticket:\n{files}\n"
           "and your own conversation: reflect on your part too (briefings, approvals, escalations, merges). Count "
           "from the conversations: approvals granted and denied, questions escalated to you, questions that went "
           "to the user.\nWrite it between `RETRO>>>` and `<<<RETRO` with the sections `## Scope`, `## What went "
           "well`, `## What didn't`, `## The agents' view` (one short paragraph per agent), `## Numbers`, and "
           "`## Actions` (each: what, who owns it (user, Coordinator, task agents or the plan), and where it gets "
           "recorded). Propose changes to how agents work; don't change files other than the plan.")
    reply = coordinator_turn(tickets, ask, "you", f"Retro for {', '.join(t['id'] for t in worked)}.")
    saved = save_blocks(tickets, reply)
    if not saved["retro"]:
        sys.exit("The Coordinator didn't write the retro in the expected format; see its chat.")
    coord = load_store(COORD)
    coord["last_retro"] = time.time()
    save_store(COORD, coord)
    print(json.dumps({"reply": reply, "path": saved["retro"]}))


def cmd_coord(tickets, text, origin=None, brief=None, refine=None):
    """One Coordinator turn. origin: the ticket whose task agent sent it. brief: write that ticket's briefing.
    refine: start asking that ticket's refinement questions, one at a time."""
    find_task_agents(tickets)
    if refine:
        t = T.find(tickets, refine)
        a = (load_store(t["id"]).get("analysis") or {})
        qs = "\n".join(f"- ({q['importance']}) {q['question']}" for q in a.get("questions", []) if isinstance(q, dict))
        src = (f"Its refinement questions, from the analysis (importance 1-5):\n{qs}" if qs else
               "It has no analysis yet: work out the questions that would change the work from the ticket, the plan "
               "and the code.")
        message = (f"Refine {t['id']}: ask me its open questions one at a time, as your role says, starting now with "
                   f"the most important one.{(' ' + text) if text else ''}\n\n{ticket_block(t)}\n\n{src}")
        shown = f"Refine {t['id']}." + (f" {text}" if text else "")
    elif brief:
        t = T.find(tickets, brief)
        brief = t["id"]
        a = (load_store(t["id"]).get("analysis") or {})
        notes = ""
        if a:
            qs = "\n".join(f"- ({q['importance']}) {q['question']}" for q in a.get("questions", []) if isinstance(q, dict))
            notes = (f"\n\nThe ticket's analysis: {a.get('summary', '')} Complexity {a.get('complexity', '?')}."
                     f"\nWork: " + "; ".join(a.get("work", [])) + (f"\nRefinement questions:\n{qs}" if qs else ""))
        message = (f"Brief the task agent for {t['id']}.{(' ' + text) if text else ''}\n\n{ticket_block(t)}{notes}"
                   + past_learnings(t))
        shown = f"Brief {t['id']}'s task agent." + (f" {text}" if text else "")
    elif origin:
        message, shown = f"[From the {origin} task agent]\n{text}", text
    else:
        message = shown = text
    reply = coordinator_turn(tickets, message, origin or "you", shown)
    out = {"reply": reply, "forwards": [{"ticket": i, "text": m} for i, m in FORWARD_RE.findall(reply)],
           "brief": None, "decisions": [{"ticket": i, "decision": d, "text": m} for d, i, m in DECISION_RE.findall(reply)]}
    out.update(save_blocks(tickets, reply, text or ""))
    out["briefs"], out["starts"] = [], START_RE.findall(reply)
    ids = {t["id"] for t in tickets}
    for tid, body in BRIEF_RE.findall(reply):
        if not tid:  # no ID on the block: the brief request, else the ticket the user named, else the one it's about
            asked = [i for i in re.findall(T.ID, text or "") if i in ids]
            named = [i for i in re.findall(T.ID, body) if i in ids]
            tid = brief or (asked[0] if len(set(asked)) == 1 else None) or \
                (max(set(named), key=named.count) if named else None)
        if tid not in ids:
            continue
        bt = T.find(tickets, tid)
        path = save_brief(bt, body)
        tst = load_store(tid)
        tst.pop("brief", None)
        tst.update(brief_path=path, brief_ts=time.time())
        save_store(tid, tst)
        text, path = read_brief(bt, tst)
        out["briefs"].append({"ticket": tid, "text": text, "path": path})
        if tid == brief:
            out["brief"], out["brief_text"], out["brief_path"] = tid, text, path
    print(json.dumps(out))


def git_in(repo, *args):
    res = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True)
    return res.returncode, (res.stdout + res.stderr).rstrip()  # keep porcelain's leading spaces


def merge_facts(t):
    """What decides whether the ticket's branch can be fast-forwarded into main."""
    repo, branch = PLAN["repo"], t.get("branch")
    facts = {"ticket": t["id"], "branch": branch, "worktree": t.get("worktree"), "problems": []}
    if not is_git(repo):
        facts["problems"].append("the plan isn't tied to a git repository")
        return facts
    if not branch:
        facts["problems"].append(f"{t['id']} has no branch")
        return facts
    base = "main" if git_in(repo, "rev-parse", "--verify", "-q", "main")[0] == 0 else "master"
    facts["main"] = base
    facts["ahead"] = int(git_in(repo, "rev-list", "--count", f"{base}..{branch}")[1] or 0)
    facts["behind"] = int(git_in(repo, "rev-list", "--count", f"{branch}..{base}")[1] or 0)
    facts["commits"] = git_in(repo, "log", "--format=%h %s", f"{base}..{branch}")[1].splitlines()
    facts["diffstat"] = git_in(repo, "diff", "--stat", f"{base}...{branch}")[1].splitlines()[-1:] or []
    facts["fast_forward"] = git_in(repo, "merge-base", "--is-ancestor", base, branch)[0] == 0
    if facts["ahead"] == 0:
        facts["problems"].append(f"{branch} has no commits that aren't in {base}")
    if not facts["fast_forward"]:
        code, out = git_in(repo, "merge-tree", "--write-tree", "--name-only", base, branch)
        conflicts = [ln for ln in out.splitlines()[1:] if ln.strip() and not ln.startswith("Auto-merging")
                     and "CONFLICT" not in ln][:20] if code == 1 else []
        facts["rebase_conflicts"] = conflicts
        facts["problems"].append(f"{base} moved on ({facts['behind']} new commits): not a fast-forward; the branch "
                                 "needs rebasing onto it" + (f", with conflicts in {', '.join(conflicts)}" if conflicts else
                                                             " (no conflicts expected)"))
    head = git_in(repo, "rev-parse", "--abbrev-ref", "HEAD")[1]
    if head != base:
        facts["problems"].append(f"the main checkout ({repo}) is on {head}, not {base}")
    dirty = [ln for ln in git_in(repo, "status", "--porcelain", "--untracked-files=no")[1].splitlines() if ln.strip()]
    if dirty:
        facts["problems"].append(f"the main checkout has uncommitted changes: {', '.join(ln[3:] for ln in dirty[:5])}")
    if t.get("worktree"):
        wdirty = [ln for ln in git_in(t["worktree"], "status", "--porcelain", "--untracked-files=no")[1].splitlines() if ln.strip()]
        if wdirty:
            facts["problems"].append(f"the worktree has uncommitted changes: {', '.join(ln[3:] for ln in wdirty[:5])}")
        facts["review_comments"] = T.review_count(t["worktree"])
        if facts["review_comments"]:
            facts["problems"].append(f"{facts['review_comments']} open REVIEW: comment(s) in the worktree")
    return facts


def set_status(tid, status):
    """Set a ticket's Status line in the plan."""
    path = os.path.realpath(PLAN["path"])
    with open(path, encoding="utf-8") as f:
        lines = f.read().split("\n")
    inside = False
    for i, line in enumerate(lines):
        m = T.HEAD_RE.match(line)
        if m:
            inside = m.group(1) == tid
        elif inside and re.match(r"^- \*\*Status\*\*:", line):
            lines[i] = re.sub(r"(\*\*Status\*\*:\s*)[^·]*?(\s*(?:·|$))", rf"\g<1>{status}\2", line, count=1)
            break
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


def cmd_mergecheck(tickets, tid):
    facts = merge_facts(T.find(tickets, tid))
    print(json.dumps(facts, indent=1))


def cmd_merge(tickets, tid):
    """Fast-forward main to the ticket's branch, then mark the ticket done in the plan."""
    t = T.find(tickets, tid)
    if PLAN.get("merge") == "pr":
        sys.exit(f"Not merged: this plan merges through pull requests (`merge: pr`). Open one with `pr`, then "
                 f"merge it with `prmerge {t['id']}`.")
    facts = merge_facts(t)
    if facts["problems"]:
        sys.exit("Not merged:\n- " + "\n- ".join(facts["problems"]))
    code, out = git_in(PLAN["repo"], "merge", "--ff-only", t["branch"])
    if code:
        sys.exit(f"Not merged: git merge --ff-only failed: {out}")
    set_status(t["id"], "done")
    head = git_in(PLAN["repo"], "log", "-1", "--format=%h %s")[1]
    print(f"Merged {t['branch']} into {facts['main']} (fast-forward, {facts['ahead']} commit(s)); {facts['main']} is now "
          f"at {head}. {t['id']} is marked done in the plan. The worktree {t.get('worktree')} and its task agent are "
          "still there; clean them up with `cleanup` once the user asks.")


def project_checks(wt):
    """The project's test, lint and format checks, read-only, as commands to run in <wt>."""
    has = lambda *names: any(os.path.exists(os.path.join(wt, n)) for n in names)  # noqa: E731
    venv = next((os.path.join(d, ".venv", "bin") for d in (wt, PLAN.get("repo") or wt)
                 if os.path.isfile(os.path.join(d, ".venv", "bin", "python"))), None)
    cmds = []
    if has("pyproject.toml", "setup.py", "setup.cfg", "pytest.ini"):
        py = os.path.join(venv, "python") if venv else "python3"
        if subprocess.run([py, "-c", "import pytest"], capture_output=True, cwd=wt).returncode == 0:
            cmds.append([py, "-m", "pytest", "-q"])
        ruff = os.path.join(venv, "ruff") if venv and os.path.isfile(os.path.join(venv, "ruff")) else shutil.which("ruff")
        if ruff:
            cmds += [[ruff, "check", "."], [ruff, "format", "--check", "."]]
    if has("package.json"):
        try:
            with open(os.path.join(wt, "package.json"), encoding="utf-8") as f:
                scripts = json.load(f).get("scripts") or {}
        except (OSError, ValueError):
            scripts = {}
        cmds += [["npm", "run", "--silent", n] for n in ("test", "lint") if n in scripts]
    if has("go.mod"):
        cmds += [["go", "test", "./..."], ["go", "vet", "./..."]]
    if has("Cargo.toml"):
        cmds += [["cargo", "test", "-q"]]
    if not cmds and has("Makefile"):
        cmds += [["make", "test"]]
    return cmds


def cmd_checks(tickets, tid):
    """Run the project's checks in the ticket's worktree (as it is now, uncommitted changes included)."""
    t = T.find(tickets, tid)
    wt = t.get("worktree")
    if not wt or not os.path.isdir(wt):
        sys.exit(f"{t['id']} has no worktree.")
    cmds = project_checks(wt)
    if not cmds:
        sys.exit(f"No checks found in {wt} (no pytest/ruff, npm test, go, cargo or make test).")
    head = git_in(wt, "log", "-1", "--format=%h %s")[1]
    dirty = len([ln for ln in git_in(wt, "status", "--porcelain")[1].splitlines() if ln.strip()])
    out, failed = [f"{t['id']} checks in {home(wt)} at {head}" + (f" + {dirty} uncommitted file(s)" if dirty else "")], 0
    env = dict(os.environ, NO_COLOR="1", PY_COLORS="0", FORCE_COLOR="0")
    for c in cmds:
        name = " ".join([os.path.basename(c[0])] + c[1:])
        try:
            res = subprocess.run(c, cwd=wt, capture_output=True, text=True, timeout=1200, env=env)
            code, text = res.returncode, (res.stdout + res.stderr).strip()
        except subprocess.TimeoutExpired:
            code, text = 1, "timed out after 20 minutes"
        except FileNotFoundError:
            code, text = 1, f"{c[0]} isn't installed"
        lines = text.splitlines()
        if code == 0:
            out.append(f"✓ {name}" + (f" — {lines[-1].strip('= ')}" if lines else ""))
        else:
            failed += 1
            out.append(f"✗ {name} (exit {code})")
            out += ["    " + ln for ln in lines[-25:]]
    print("\n".join(out))
    sys.exit(1 if failed else 0)


def home(p):
    return p.replace(os.path.expanduser("~"), "~", 1) if p else p


def copy_to_clipboard(text):
    for tool in (["pbcopy"], ["wl-copy"], ["xclip", "-selection", "clipboard"]):
        try:
            if subprocess.run(tool, input=text, text=True, capture_output=True).returncode == 0:
                return True
        except FileNotFoundError:
            continue
    return False


def forge(repo):
    """Where the repo's pull requests live: "github" or "gitlab", from the origin remote's host."""
    url = git_in(repo, "remote", "get-url", "origin")[1].lower()
    return "gitlab" if "gitlab" in url else "github"


def run_cli(args, repo, input=None):
    res = subprocess.run(args, capture_output=True, text=True, cwd=repo, input=input)
    return res.returncode, (res.stdout if res.returncode == 0 else (res.stderr or res.stdout)).strip()


def pr_info(repo, branch):
    """The open or latest pull request (GitHub) / merge request (GitLab) for <branch>, normalised, or None."""
    if forge(repo) == "gitlab":
        code, out = run_cli(["glab", "mr", "view", branch, "-F", "json"], repo)
        if code:
            return None
        m = json.loads(out)
        pipeline = (m.get("head_pipeline") or m.get("pipeline") or {}).get("status") or ""
        checks = {"success": "pass", "skipped": "pass", "manual": "pass", "": "none",
                  "failed": "fail", "canceled": "fail"}.get(pipeline, "pending")
        return {"number": m.get("iid"), "url": m.get("web_url"), "draft": bool(m.get("draft") or m.get("work_in_progress")),
                "state": {"opened": "open"}.get(m.get("state"), m.get("state")), "head": m.get("sha") or "",
                "base": m.get("target_branch"), "conflicts": bool(m.get("has_conflicts")),
                "checks": checks, "failing": [f"pipeline {pipeline}"] if checks == "fail" else [],
                "changes_requested": False, "status": m.get("detailed_merge_status") or m.get("merge_status") or ""}
    code, out = run_cli(["gh", "pr", "view", branch, "--json", "number,url,state,isDraft,headRefOid,baseRefName,"
                         "mergeable,mergeStateStatus,reviewDecision,statusCheckRollup"], repo)
    if code:
        return None
    m = json.loads(out)
    failing, pending = [], []
    for c in m.get("statusCheckRollup") or []:
        name = c.get("name") or c.get("context") or "check"
        result = (c.get("conclusion") or c.get("state") or "").upper()
        if (c.get("status") or "COMPLETED").upper() != "COMPLETED" or result in ("PENDING", "EXPECTED", ""):
            pending.append(name)
        elif result not in ("SUCCESS", "NEUTRAL", "SKIPPED"):
            failing.append(f"{name} ({result.lower()})")
    checks = "fail" if failing else "pending" if pending else "pass" if m.get("statusCheckRollup") else "none"
    return {"number": m.get("number"), "url": m.get("url"), "draft": bool(m.get("isDraft")),
            "state": (m.get("state") or "").lower(), "head": m.get("headRefOid") or "", "base": m.get("baseRefName"),
            "conflicts": m.get("mergeable") == "CONFLICTING", "checks": checks, "failing": failing,
            "pending": pending, "changes_requested": m.get("reviewDecision") == "CHANGES_REQUESTED",
            "status": (m.get("mergeStateStatus") or "").lower()}


def ticket_branch(t):
    repo, branch = PLAN["repo"], t.get("branch")
    if not is_git(repo) or not branch:
        sys.exit(f"{t['id']} has no branch.")
    if branch in ("main", "master") or not branch.lower().startswith(t["id"].lower() + "/"):
        sys.exit(f"Refusing {branch}: only a ticket's own branch ({t['id'].lower()}/...) goes through a pull request.")
    return repo, branch


def cmd_pr(tickets, tid, body):
    """Push the ticket's branch (never main, never forced) and open a pull request for it."""
    t = T.find(tickets, tid)
    repo, branch = ticket_branch(t)
    code, out = git_in(repo, "push", "-u", "origin", f"{branch}:{branch}")
    if code:
        sys.exit(f"Push failed: {out}")
    info = pr_info(repo, branch)
    if info and info["state"] == "open":
        copied = " (link copied to the clipboard)" if copy_to_clipboard(info["url"]) else ""
        print(f"Pushed {branch}. Its pull request is already open, now at the pushed commit: {info['url']}{copied}")
        return
    title = git_in(repo, "log", "--reverse", "--format=%s", f"main..{branch}")[1].splitlines()
    title = title[0] if title else f"{t['id']}: {t['title']}"
    body = body.strip() or f"Refs: {t['id']}"
    if forge(repo) == "gitlab":
        args = ["glab", "mr", "create", "--source-branch", branch, "--target-branch", "main", "--title", title,
                "--description", body, "--yes"]
    else:
        args = ["gh", "pr", "create", "--base", "main", "--head", branch, "--title", title, "--body", body]
    code, out = run_cli(args, repo)
    if code:
        sys.exit(f"Pushed {branch}, but the pull request couldn't be opened: {out}")
    url = next((w for w in reversed(out.split()) if w.startswith("http")), out.splitlines()[-1] if out else "")
    copied = " (link copied to the clipboard)" if url.startswith("http") and copy_to_clipboard(url) else ""
    print(f"Pushed {branch} and opened {url}{copied}")


def pr_facts(t):
    """What decides whether the ticket's pull request can be merged."""
    repo, branch = ticket_branch(t)
    git_in(repo, "fetch", "-q", "origin")
    code, local = git_in(repo, "rev-parse", "--verify", "-q", f"refs/heads/{branch}")
    if code:
        sys.exit(f"{branch} isn't a local branch.")
    info = pr_info(repo, branch)
    facts = {"ticket": t["id"], "branch": branch, "forge": forge(repo), "local_head": local[:12], "pr": info,
             "problems": []}
    p = facts["problems"]
    if not info:
        p.append(f"{branch} has no pull request: open one with `pr` first")
        return facts
    if info["state"] == "merged":
        p.append(f"the pull request is already merged: {info['url']}")
        return facts
    if info["state"] != "open":
        p.append(f"the pull request is {info['state']}: {info['url']}")
    if info["draft"]:
        p.append("the pull request is a draft")
    if info["base"] not in ("main", "master"):
        p.append(f"the pull request targets {info['base']}, not main")
    if info["head"] and info["head"] != local:
        p.append(f"the pull request's head ({info['head'][:12]}) isn't the local branch ({local[:12]}): push the "
                 "branch with `pr` (or the remote has commits the branch doesn't), then check again")
    if info["conflicts"]:
        p.append("the pull request has conflicts with main: the task agent rebases onto main, then push with `pr`")
    if info["checks"] == "fail":
        p.append("checks fail: " + ", ".join(info["failing"]))
    elif info["checks"] == "pending":
        p.append("checks are still running: " + ", ".join(info.get("pending") or ["pipeline"]))
    if info["changes_requested"]:
        p.append("a reviewer requested changes")
    if t.get("worktree"):
        dirty = [ln for ln in git_in(t["worktree"], "status", "--porcelain", "--untracked-files=no")[1].splitlines()
                 if ln.strip()]
        if dirty:
            p.append(f"the worktree has uncommitted changes: {', '.join(ln[3:] for ln in dirty[:5])}")
        if T.review_count(t["worktree"]):
            p.append(f"{T.review_count(t['worktree'])} open REVIEW: comment(s) in the worktree")
    return facts


PR_THREADS = """query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) { pullRequest(number: $number) {
    reviewThreads(first: 100) { nodes { isResolved isOutdated path line startLine
      comments(first: 50) { nodes { author { login } body createdAt } } } }
    reviews(first: 50) { nodes { author { login } state body submittedAt } }
    comments(first: 100) { nodes { author { login } body createdAt } } } } }"""


def cmd_prcomments(tickets, tid):
    """The ticket's PR review threads (path, line, resolved, the conversation) and its other comments."""
    t = T.find(tickets, tid)
    repo, branch = ticket_branch(t)
    info = pr_info(repo, branch)
    if not info:
        sys.exit(f"{branch} has no pull request.")
    out = [f"{info['url']} ({info['state']})"]
    if forge(repo) == "gitlab":
        code, text = run_cli(["glab", "mr", "view", branch, "--comments"], repo)
        if code:
            sys.exit(f"glab couldn't read the comments: {text}")
        print("\n".join(out) + "\n\n" + text)
        return
    m = re.search(r"github\.com/([^/]+)/([^/]+)/pull/(\d+)", info["url"] or "")
    if not m:
        sys.exit(f"Not a GitHub pull request: {info['url']}")
    code, text = run_cli(["gh", "api", "graphql", "-f", f"query={PR_THREADS}", "-F", f"owner={m.group(1)}",
                          "-F", f"name={m.group(2)}", "-F", f"number={m.group(3)}"], repo)
    if code:
        sys.exit(f"gh couldn't read the comments: {text}")
    pr = json.loads(text)["data"]["repository"]["pullRequest"]
    threads = pr["reviewThreads"]["nodes"]
    open_ = [x for x in threads if not x["isResolved"]]
    out.append(f"Review threads: {len(open_)} open, {len(threads) - len(open_)} resolved")
    for x in sorted(threads, key=lambda x: (x["isResolved"], x["path"], x["line"] or 0)):
        span = x.get("startLine") and x["startLine"] != x["line"]
        where = f"{x['path']}:{x['startLine']}-{x['line']}" if span else f"{x['path']}:{x['line'] or '?'}"
        flags = ("resolved" if x["isResolved"] else "OPEN") + (", outdated" if x["isOutdated"] else "")
        out.append(f"\n[{flags}] {where}")
        for c in x["comments"]["nodes"]:
            who = (c.get("author") or {}).get("login", "?")
            out.append(f"  {who}: " + c["body"].strip().replace("\n", "\n    "))
    summaries = [r for r in pr["reviews"]["nodes"] if (r.get("body") or "").strip()]
    general = pr["comments"]["nodes"]
    if summaries or general:
        out.append("\nOther comments:")
        for r in summaries:
            out.append(f"  {(r.get('author') or {}).get('login', '?')} ({r['state'].lower()} review): {r['body'].strip()}")
        for c in general:
            out.append(f"  {(c.get('author') or {}).get('login', '?')}: {c['body'].strip()}")
    print("\n".join(out))


def cmd_prcheck(tickets, tid):
    print(json.dumps(pr_facts(T.find(tickets, tid)), indent=1))


def cmd_prmerge(tickets, tid):
    """Merge the ticket's pull request on GitHub/GitLab, at exactly the commit that was checked, then bring the
    local main up to date (fast-forward only) and mark the ticket done. Never forced, never --admin, and the
    remote branch is left alone."""
    t = T.find(tickets, tid)
    facts = pr_facts(t)
    if facts["problems"]:
        sys.exit("Not merged:\n- " + "\n- ".join(facts["problems"]))
    repo, info = PLAN["repo"], facts["pr"]
    method = PLAN.get("merge_method") if PLAN.get("merge_method") in ("merge", "squash", "rebase") else "merge"
    if facts["forge"] == "gitlab":
        args = ["glab", "mr", "merge", str(info["number"]), "--yes", "--sha", info["head"]]
        args += {"squash": ["--squash"], "rebase": ["--rebase"]}.get(method, [])
    else:
        args = ["gh", "pr", "merge", str(info["number"]), f"--{method}", "--match-head-commit", info["head"]]
    code, out = run_cli(args, repo)
    if code:
        sys.exit(f"Not merged: {out}")
    after = pr_info(repo, facts["branch"]) or {}
    if after.get("state") != "merged":
        sys.exit(f"The merge was accepted but the pull request isn't merged yet ({after.get('status') or 'queued'}): "
                 f"{info['url']}. Check again with `prcheck`.")
    set_status(t["id"], "done")
    base = info["base"]
    git_in(repo, "fetch", "-q", "origin", base)
    head = git_in(repo, "rev-parse", "--abbrev-ref", "HEAD")[1]
    dirty = [ln for ln in git_in(repo, "status", "--porcelain", "--untracked-files=no")[1].splitlines() if ln.strip()]
    if head == base and not dirty and git_in(repo, "merge", "--ff-only", f"origin/{base}")[0] == 0:
        local = f"Local {base} fast-forwarded to {git_in(repo, 'log', '-1', '--format=%h %s')[1]}."
    else:
        local = (f"Local {base} wasn't updated (the main checkout is on {head}"
                 + (", with uncommitted changes" if dirty else "") + "): the user pulls it.")
    print(f"Merged {info['url']} ({method}). {t['id']} is marked done in the plan. {local} The worktree "
          f"{t.get('worktree')}, the task agent and the remote branch are still there; clean up with `cleanup` "
          "once the user asks.")


def task_profile(t):
    """The Codex profile (name, file) that holds the ticket's task-agent role."""
    name = "board-" + re.sub(r"[^a-z0-9]+", "-", f"{PLAN['name']}-{t['id']}".lower()).strip("-")
    home = os.path.expanduser(os.environ.get("CODEX_HOME") or "~/.codex")
    return name, os.path.join(home, f"{name}.config.toml")


def cmd_cleanup(tickets, tid):
    """After a merge: close the task agent's tab, remove the worktree and the local branch, drop its profile.
    Only what's safe: the branch must be in main, the worktree clean, the agent not working. Nothing is forced,
    nothing is pushed or deleted on the remote."""
    t = T.find(tickets, tid)
    repo, branch, worktree = PLAN["repo"], t.get("branch"), t.get("worktree")
    if not is_git(repo):
        sys.exit("This plan isn't tied to a git repository.")
    if not branch and not worktree:
        sys.exit(f"Nothing to clean up: {t['id']} has no branch or worktree.")
    base = "main" if git_in(repo, "rev-parse", "--verify", "-q", "main")[0] == 0 else "master"
    problems, via_pr = [], None
    if branch and git_in(repo, "merge-base", "--is-ancestor", branch, base)[0] != 0:
        info = pr_info(repo, branch) if PLAN.get("merge") == "pr" else None
        if info and info["state"] == "merged" and info["head"] == git_in(repo, "rev-parse", branch)[1]:
            via_pr = info["url"]  # squashed or rebased: merged, though not as these commits
    if branch and not via_pr and git_in(repo, "merge-base", "--is-ancestor", branch, base)[0] != 0:
        ahead = git_in(repo, "rev-list", "--count", f"{base}..{branch}")[1]
        problems.append(f"{branch} isn't merged into {base} ({ahead} commit(s) not in {base}): merge it first")
    if worktree and os.path.isdir(worktree):
        dirty = [ln for ln in git_in(worktree, "status", "--porcelain")[1].splitlines() if ln.strip()]
        if dirty:
            problems.append(f"the worktree {worktree} has uncommitted or untracked files: "
                            + ", ".join(ln[3:] for ln in dirty[:8]) + (" …" if len(dirty) > 8 else ""))
    find_task_agents(tickets)
    agent = t.get("task_agent")
    if agent and agent.get("status") == "working":
        problems.append(f"its task agent (pane {agent['pane']}) is still working")
    if problems:
        sys.exit(f"Not cleaned up ({t['id']}):\n- " + "\n- ".join(problems))

    done, notes = [], []
    if agent:
        tabs, _ = herdr_json("tab", "list")
        tab = next((x for x in (tabs or {}).get("tabs", []) if x.get("tab_id") == agent.get("tab")), None)
        if tab and tab.get("label") == f"{t['id']} task" and tab.get("pane_count") == 1:
            _, err = herdr_json("tab", "close", tab["tab_id"])
            if err:
                sys.exit(f"Not cleaned up: couldn't close the task agent's tab {tab['tab_id']}: {err}")
            done.append(f"closed the task agent's herdr tab ({tab['tab_id']})")
        else:
            notes.append(f"left the task agent's pane {agent['pane']} open: its tab isn't the board's \"{t['id']} task\" "
                         "tab with only that pane")
    if worktree and os.path.isdir(worktree):
        code, out = git_in(repo, "worktree", "remove", worktree)
        if code:
            sys.exit(f"Stopped after: {'; '.join(done) or 'nothing'}. git worktree remove failed: {out}")
        done.append(f"removed the worktree {worktree}")
    if branch and git_in(repo, "rev-parse", "--verify", "-q", f"refs/heads/{branch}")[0] == 0:
        code, out = git_in(repo, "branch", "-D" if via_pr else "-d", branch)
        if code:
            sys.exit(f"Stopped after: {'; '.join(done)}. git branch -d failed: {out}")
        done.append(f"deleted the local branch {branch} " + (f"(its pull request was merged at that commit: {via_pr})"
                                                               if via_pr else f"(it's in {base})"))
        if git_in(repo, "rev-parse", "--verify", "-q", f"refs/remotes/origin/{branch}")[0] == 0:
            notes.append(f"origin/{branch} is still on the remote; deleting it is the user's call")
    _, profile = task_profile(t)
    if os.path.isfile(profile):
        os.remove(profile)
        done.append("removed its Codex profile")
    if not os.path.isfile(learnings_path(t["id"])):
        notes.append(f"{t['id']} has no key learnings yet; they can still be written from its conversation and commits")
    print(f"Cleaned up {t['id']}: " + "; ".join(done or ["nothing was left"]) + "."
          + "".join(f"\nNote: {n}." for n in notes))


def cmd_task_start(tickets, tid):
    """Make sure the ticket has a worktree and a task agent in its own herdr tab."""
    t = T.find(tickets, tid)
    repo = PLAN["repo"]
    if not is_git(repo):
        sys.exit("This plan isn't tied to a git repository: add `repo: <path>` to its front matter.")
    if os.environ.get("HERDR_ENV") != "1":
        sys.exit("Task agents run in herdr tabs: open Neovim inside herdr.")
    if not read_brief(t, load_store(t["id"]))[1]:
        sys.exit(f"{t['id']} has no briefing yet; the Coordinator writes it first.")
    find_task_agents(tickets)
    if t["task_agent"]:
        print(json.dumps({"pane": t["task_agent"]["pane"], "worktree": t["worktree"], "branch": t["branch"],
                          "existing": True}))
        return
    branch, worktree = t.get("branch"), t.get("worktree")
    if not worktree:
        slug = re.sub(r"[^a-z0-9]+", "-", t["title"].lower().replace("`", "")).strip("-")[:40].rstrip("-")
        branch = branch or f"{t['id'].lower()}/{slug}"
        worktree = os.path.join(repo.rstrip("/") + "-worktrees", f"{t['id'].lower()}-{slug}")
        base = "main" if git_in(repo, "rev-parse", "--verify", "-q", "main")[0] == 0 else "HEAD"
        if t.get("branch"):
            code, out = git_in(repo, "worktree", "add", worktree, branch)
        else:
            code, out = git_in(repo, "worktree", "add", "-b", branch, worktree, base)
        if code:
            sys.exit(f"Couldn't create the worktree: {out}")
    workspace = (os.environ.get("HERDR_PANE_ID") or "w1:").split(":")[0]
    tab, err = herdr_json("tab", "create", "--workspace", workspace, "--cwd", worktree,
                          "--label", f"{t['id']} task", "--no-focus")
    if not tab:
        sys.exit(f"Couldn't open a herdr tab: {err}")
    pane = tab["root_pane"]["pane_id"]
    # The role goes in a Codex profile: herdr types the start command into a shell, which caps a line
    # at 1024 bytes, too short for the role itself.
    profile, profile_file = task_profile(t)
    with open(profile_file, "w", encoding="utf-8") as f:
        f.write("# Written by the ticket board (board.py): the task agent's role for this ticket.\n")
        f.write("developer_instructions = " + json.dumps(task_role(t, worktree, branch), ensure_ascii=False) + "\n")
    _, err = herdr_json("agent", "start", f"codex-{t['id'].lower()}", "--kind", "codex", "--pane", pane,
                        "--timeout", "120000", "--", "-p", profile, "-s", "workspace-write", "-C", worktree)
    waiting = False
    if err:
        agent, _ = herdr_json("agent", "get", pane)
        if (agent or {}).get("agent", {}).get("agent_status") != "blocked":
            sys.exit(f"Codex didn't start in its tab: {err}")
        waiting = True  # a startup prompt (trusting the folder, an update): the user answers it in the tab
    print(json.dumps({"pane": pane, "worktree": worktree, "branch": branch, "existing": False,
                      "waiting": waiting}))


def agent_info(pane):
    result, _ = herdr_json("agent", "get", pane)
    return (result or {}).get("agent") or {}


def agent_screen(pane, lines=60):
    res = subprocess.run(["herdr", "agent", "read", pane, "--source", "recent-unwrapped", "--lines", str(lines)],
                         capture_output=True, text=True)
    return res.stdout if res.returncode == 0 else ""


def settle(pane):
    """Wait until the agent stops working (idle, done or blocked). Returns the status."""
    for _ in range(40):  # a status change can lag the key press that caused it
        if agent_info(pane).get("agent_status") != "working":
            break
        subprocess.run(["herdr", "agent", "wait", pane, "--timeout", str(TASK_WAIT_MS)], capture_output=True)
    return agent_info(pane).get("agent_status")


def task_note(tid, who, text):
    st = load_store(tid)
    st.setdefault("task", []).append({"who": who, "text": text, "ts": time.time()})
    save_store(tid, st)


def act(pane, decision, text):
    """Answer the approval prompt on the agent's screen."""
    if decision == "APPROVE":
        subprocess.run(["herdr", "agent", "send-keys", pane, "enter"], capture_output=True)
    else:  # DENY: refuse, then tell it what to do instead
        subprocess.run(["herdr", "agent", "send-keys", pane, "esc"], capture_output=True)
        for _ in range(20):
            if agent_info(pane).get("agent_status") != "blocked":
                break
            time.sleep(0.25)
        if text:
            subprocess.run(["herdr", "agent", "prompt", pane, f"[From the Coordinator] {text}"], capture_output=True)
    time.sleep(1)  # let it leave the prompt before we wait on it


def resolve_approvals(tickets, t, pane, decided=None):
    """While the agent waits on an approval prompt, have the Coordinator decide and press the keys.
    Returns None when the agent got going again, or the question for the user."""
    for _ in range(10):
        if settle(pane) != "blocked":
            return None
        if decided:
            decision, text = decided
            decided = None
        else:
            screen = "\n".join(ln.rstrip() for ln in agent_screen(pane).splitlines() if ln.strip())[-4000:]
            ask = (f"[Approval request from the {t['id']} task agent]\nIt's in worktree {t.get('worktree')} on branch "
                   f"{t.get('branch')}. Its screen:\n```\n{screen}\n```\nCheck what it asks, then end with one line: "
                   f"APPROVE {t['id']}, DENY {t['id']}: <what to do instead>, or ASK USER {t['id']}: <question>.")
            reply = coordinator_turn(tickets, ask, t["id"], "⏸ waiting for approval (screen sent to the Coordinator)")
            found = [(d, m) for d, i, m in DECISION_RE.findall(reply) if i == t["id"]]
            if not found or found[-1][0] == "ASK USER":
                question = found[-1][1] if found else reply.strip().splitlines()[-1]
                task_note(t["id"], "coordinator", f"⏸ Needs you: {question}")
                return question
            decision, text = found[-1]
        task_note(t["id"], "coordinator", "✓ approved" if decision == "APPROVE" else f"✗ denied: {text}")
        act(pane, decision, text)
    return "It keeps stopping for approvals; have a look in its tab."


def finish_turn(tickets, t, pane, tpath, offset, nonce=None):
    """Drive the agent to the end of its turn and return its reply (or why there isn't one)."""
    R = review_py()
    question = resolve_approvals(tickets, t, pane)
    if question:
        return None, question
    settle(pane)
    if tpath:
        for _ in range(20):  # transcripts can land a moment after the agent goes idle
            text = R.reply_from_transcript(agent_info(pane).get("agent") or "codex", tpath, offset)
            if text:
                return ((R.between_markers(text, nonce) if nonce else None) or text), None
            time.sleep(0.25)
    text = R.between_markers(R.read_screen(pane), nonce) if nonce else None
    return text or "(It finished, but its reply couldn't be picked out; see its tab.)", None


def cmd_task_send(tickets, tid, text, sender):
    """Send a message to the ticket's task agent and see its turn through, approvals included.
    sender: you, coordinator or briefing."""
    t = T.find(tickets, tid)
    find_task_agents(tickets)
    if not t["task_agent"]:
        sys.exit(f"{t['id']} has no task agent running. Press s to start one.")
    pane = t["task_agent"]["pane"]
    if sender == "briefing":
        st = load_store(t["id"])
        _, path = read_brief(t, st)
        if not path:
            sys.exit(f"{t['id']} has no briefing yet.")
        again = any(e.get("who") == "briefing" for e in st.get("task", []))
        message = (f"Your briefing for {t['id']} was updated: {path}. Re-read it and adjust your work." if again else
                   f"Your briefing for {t['id']}, from the Coordinator, is in {path}. Read it, then start.")
        text = path
    elif sender == "coordinator":
        message = f"[From the Coordinator]\n{text}"
    else:
        message = text
    task_note(t["id"], sender, text)
    reply, question = agent_turn(tickets, t, pane, message)
    print(json.dumps({"reply": reply, "needs_user": question,
                      "escalations": ESCALATE_RE.findall(reply or "")}))


def agent_turn(tickets, t, pane, message):
    """Send <message> to the task agent, see its turn through (approvals included), note its reply.
    Returns (reply, question for the user)."""
    question = resolve_approvals(tickets, t, pane)  # a prompt left over from before
    if question:
        return None, question
    R = review_py()
    agent = agent_info(pane)
    tpath = R.transcript_path(agent)
    offset = os.path.getsize(tpath) if tpath else 0
    nonce = os.urandom(3).hex()
    begin, end = R.marker_pair(nonce)
    message += (f"\n\nFormat: start your answer with {begin} on its own line and finish it with "
                f"{end} on its own line; only the text between them is shown to the user.")
    _, err = herdr_json("agent", "prompt", pane, message)
    if err:
        task_note(t["id"], "error", err)
        return None, err
    time.sleep(1)
    reply, question = finish_turn(tickets, t, pane, tpath, offset, nonce)
    if reply:
        task_note(t["id"], "agent", reply)
    return reply, question


def cmd_approve(tickets, tid, decision=None, text=""):
    """The agent is waiting on an approval prompt: the Coordinator decides (or apply its earlier decision),
    then see the turn through."""
    t = T.find(tickets, tid)
    find_task_agents(tickets)
    if not t["task_agent"]:
        sys.exit(f"{t['id']} has no task agent running.")
    pane = t["task_agent"]["pane"]
    R = review_py()
    tpath = R.transcript_path(agent_info(pane))
    offset = os.path.getsize(tpath) if tpath else 0
    if decision:
        question = resolve_approvals(tickets, t, pane, (decision, text))
        reply, more = (None, question) if question else finish_turn(tickets, t, pane, tpath, offset)
    else:
        reply, more = finish_turn(tickets, t, pane, tpath, offset)
    if reply:
        task_note(t["id"], "agent", reply)
    print(json.dumps({"reply": reply, "needs_user": more, "escalations": ESCALATE_RE.findall(reply or "")}))

# ---------------------------------------------------------------------------

def opt(argv, name, default, cast=int):
    if name in argv:
        i = argv.index(name)
        val = argv[i + 1]
        del argv[i:i + 2]
        return cast(val)
    return default


def main(argv):
    width = opt(argv, "--width", 120)
    up = opt(argv, "--up", 1)
    down = opt(argv, "--down", 99)
    plan = opt(argv, "--plan", None, os.path.expanduser)
    cmd = argv[0] if argv else ""
    if cmd == "plans":
        print(json.dumps({"dir": PLANS_DIR, "plans": find_plans()}))
        return
    if cmd == "copy":
        text = sys.stdin.read().strip("\n")
        ok = copy_to_clipboard(text)
        print(f"Copied {len(text)} characters to the clipboard." if ok else "No clipboard tool (pbcopy, wl-copy, xclip).")
        sys.exit(0 if ok else 1)
    if cmd == "check" and plan:
        info, tickets, problems = check(plan)
        print(f"{info['title']}: {len(tickets)} tickets, code: {info['repo'] or 'none'}")
        for p in problems:
            print("  ✗ " + p)
        print("  ✓ no problems" if not problems else "")
        sys.exit(1 if problems else 0)
    if not plan:
        sys.exit(__doc__)
    if cmd == "agents":
        tickets = light_plan(plan)
        find_task_agents(tickets)
        print(json.dumps({"agents": {t["id"]: t["task_agent"] for t in tickets},
                          "coordinator": load_store(COORD).get("chat", [])}))
        return
    if cmd == "notes" and len(argv) > 1:
        t = T.find(light_plan(plan), argv[1])
        print(json.dumps({"notes": public(t, load_store(t["id"])), "coordinator": load_store(COORD).get("chat", [])}))
        return
    tickets = load_plan(plan)
    if cmd == "data":
        ids = {t["id"]: t for t in tickets}
        find_task_agents(tickets)
        for t in tickets:
            t["icon"] = T.ICON[t["state"]]
            t["dag"] = draw(tickets, ids, t["id"], width, up, down)
            t["notes"] = public(t, load_store(t["id"]))
        coord = load_store(COORD)
        print(json.dumps({"plan": {k: PLAN[k] for k in ("path", "name", "title", "repo")},
                          "tickets": tickets, "chain": T.longest_open_chain(tickets),
                          "all": draw(tickets, ids, "all", width, 0, 0),
                          "coordinator": coord.get("chat", []),
                          "herdr": os.environ.get("HERDR_ENV") == "1"}))
    elif cmd == "coord":
        origin = opt(argv, "--from", None, str)
        brief = opt(argv, "--brief", None, str)
        refine = opt(argv, "--refine", None, str)
        cmd_coord(tickets, sys.stdin.read().strip(), origin, brief, refine.upper() if refine else None)
    elif cmd == "task-start" and len(argv) > 1:
        cmd_task_start(tickets, argv[1].upper())
    elif cmd == "learnings" and len(argv) > 1:
        cmd_learnings(tickets, argv[1].upper())
    elif cmd == "retro":
        cmd_retro(tickets)
    elif cmd == "coord-handoff":
        cmd_coord_handoff(tickets)
    elif cmd == "mergecheck" and len(argv) > 1:
        cmd_mergecheck(tickets, argv[1].upper())
    elif cmd == "merge" and len(argv) > 1:
        cmd_merge(tickets, argv[1].upper())
    elif cmd == "checks" and len(argv) > 1:
        cmd_checks(tickets, argv[1].upper())
    elif cmd == "cleanup" and len(argv) > 1:
        cmd_cleanup(tickets, argv[1].upper())
    elif cmd == "pr" and len(argv) > 1:
        cmd_pr(tickets, argv[1].upper(), sys.stdin.read())
    elif cmd == "prcomments" and len(argv) > 1:
        cmd_prcomments(tickets, argv[1].upper())
    elif cmd == "prcheck" and len(argv) > 1:
        cmd_prcheck(tickets, argv[1].upper())
    elif cmd == "prmerge" and len(argv) > 1:
        cmd_prmerge(tickets, argv[1].upper())
    elif cmd == "approve" and len(argv) > 1:
        decision = opt(argv, "--decision", None, str)
        cmd_approve(tickets, argv[1].upper(), decision.upper() if decision else None, sys.stdin.read().strip() if decision else "")
    elif cmd == "task-send" and len(argv) > 1:
        sender = opt(argv, "--as", "you", str)
        cmd_task_send(tickets, argv[1].upper(), sys.stdin.read().strip(), sender)
    elif cmd == "dag" and len(argv) > 1:
        ids = {t["id"]: t for t in tickets}
        focus = "all" if argv[1] == "all" else T.find(tickets, argv[1])["id"]
        print(json.dumps(draw(tickets, ids, focus, width, up, down)))
    elif cmd == "analyze" and len(argv) > 1:
        cmd_analyze(tickets, argv[1].upper())
    elif cmd == "ask" and len(argv) > 1:
        cmd_ask(tickets, argv[1].upper(), sys.stdin.read())
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except BrokenPipeError:
        pass
