#!/usr/bin/env python3
"""Backend of the Neovim ticket board (Space ft). Builds on tickets.py.

Plans live outside the repos, in ~/notes/plans/ (or $TICKET_PLANS_DIR): one Markdown file per plan,
<name>.md, in the format the `ticket-plan` skill writes. A plan may name the code it's about with
`repo:` in its front matter; then Codex reads that code, and git branches `t<n>/...` add live state.

  board.py plans                                  the plans found (JSON)
  board.py check --plan P                         problems in a plan (exit 1 if any)
  board.py data --plan P --width N                tickets, graphs, analyses and chats (JSON)
  board.py dag <ID> --plan P --width N [--up K]   one ticket's graph (JSON); ID "all" = whole plan
  board.py analyze <ID> --plan P                  ask Codex for a short analysis (JSON)
  board.py ask <ID> --plan P                      ask Codex about the ticket; the question on stdin

Analyses and chats are kept in ~/notes/tickets/<plan>/<ID>.json. Codex runs read-only; a
ticket's chat continues the session its analysis started.
"""

import glob
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import tickets as T  # noqa: E402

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
            "cwd": repo or os.path.dirname(os.path.realpath(path))}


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


def ticket_hash(t):
    return hashlib.sha1((t["title"] + "\n" + "\n".join(t["body"])).encode()).hexdigest()[:12]


def ticket_block(t):
    deps = ", ".join(t["depends"]) or "nothing"
    return (f"Ticket {t['id']} — {t['title']} (state: {T.LABEL[t['state']]}; depends on: {deps})\n"
            + "\n".join(t["body"]))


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
            "chat": st.get("chat", [])}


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
    if cmd == "check" and plan:
        info, tickets, problems = check(plan)
        print(f"{info['title']}: {len(tickets)} tickets, code: {info['repo'] or 'none'}")
        for p in problems:
            print("  ✗ " + p)
        print("  ✓ no problems" if not problems else "")
        sys.exit(1 if problems else 0)
    if not plan:
        sys.exit(__doc__)
    tickets = load_plan(plan)
    if cmd == "data":
        ids = {t["id"]: t for t in tickets}
        for t in tickets:
            t["icon"] = T.ICON[t["state"]]
            t["dag"] = draw(tickets, ids, t["id"], width, up, down)
            t["notes"] = public(t, load_store(t["id"]))
        print(json.dumps({"plan": {k: PLAN[k] for k in ("path", "name", "title", "repo")},
                          "tickets": tickets, "chain": T.longest_open_chain(tickets),
                          "all": draw(tickets, ids, "all", width, 0, 0)}))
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
