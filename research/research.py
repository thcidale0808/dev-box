#!/usr/bin/env python3
"""Backend of the research board (Neovim, Space fr) and helper for the research skill.

Each idea is researched in its own folder, $RESEARCH_DIR/<slug>/ (default ~/notes/research):
  research.md    the living document: problem, goal, solution, decisions, open questions, sources, tickets
                 (format: skills/research/SKILL.md)
  chat.md        the conversation with the researcher, appended as you talk
  notes/         the researcher's longer notes, linked from the sources
  .session.json  the researcher's Claude Code session (internal)

Signing off turns research.md into a plan, $TICKET_PLANS_DIR/<slug>.md (default ~/notes/plans), in the
format the ticket board reads.

  research.py new "<title>" [--idea "<the idea>"] [--json]   a new idea's folder and research.md: prints its path
  research.py check <research.md>       validate the format the board reads
  research.py list                      every research (JSON), most recent first
  research.py data <dir>                one research, parsed (JSON)
  research.py ask <dir>                 one turn with the researcher (Claude Code); message on stdin (JSON)
  research.py signoff <dir> [--force]   write the plan (JSON); --force signs off with questions still open
"""
import glob
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "tickets"))
sys.path.insert(0, os.path.expanduser("~/.config/tickets"))
import tickets as T  # noqa: E402

RESEARCH_DIR = os.path.expanduser(os.environ.get("RESEARCH_DIR") or "~/notes/research")
PLANS_DIR = os.path.expanduser(os.environ.get("TICKET_PLANS_DIR") or "~/notes/plans")
CODE_DIR = os.path.expanduser(os.environ.get("RESEARCH_CODE_DIR") or "~/code")
CLAUDE = os.environ.get("RESEARCH_AGENT") or "claude"
SKILL = os.path.join(os.path.dirname(HERE), "skills", "research", "SKILL.md")
SECTIONS = ["Problem", "Goal", "Solution", "Decisions", "Open questions", "External sources", "Internal sources",
            "Tickets"]
STAGES = ["research", "grilling", "drafting", "ready", "signed off"]
MSG_RE = re.compile(r"^<!-- msg: (you|researcher) · ([^>]*?) -->$", re.M)
LINK_RE = re.compile(r"^- \[(?P<title>[^\]]+)\]\((?P<url>[^)\s]+)\)(?P<rest>.*)$")
PATH_RE = re.compile(r"^- `(?P<path>[^`]+)`(?:\s*·\s*(?P<note>.*))?$")
NONE_RE = re.compile(r"^(none|not yet|nothing yet|n/a|—|-)\.?$", re.I)


def now():
    return time.strftime("%Y-%m-%d %H:%M")


def home(p):
    return p.replace(os.path.expanduser("~"), "~", 1) if p else p


# ---- research.md ----

def front_matter(text):
    meta, body = {}, text
    m = re.match(r"---\n(.*?)\n---\n?", text, re.S)
    if m:
        body = text[m.end():]
        for line in m.group(1).splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                meta[k.strip()] = v.strip().strip('"')
    return meta, body


def set_meta(path, **changes):
    """Set front-matter keys in place, keeping the rest of the file as it is."""
    with open(path, encoding="utf-8") as f:
        text = f.read()
    m = re.match(r"---\n(.*?)\n---\n?", text, re.S)
    lines = m.group(1).splitlines() if m else []
    rest = text[m.end():] if m else text
    for k, v in changes.items():
        for i, line in enumerate(lines):
            if line.split(":", 1)[0].strip() == k:
                lines[i] = f"{k}: {v}"
                break
        else:
            lines.append(f"{k}: {v}")
    with open(path, "w", encoding="utf-8") as f:
        f.write("---\n" + "\n".join(lines) + "\n---\n" + rest)


def sections(body):
    out, name, buf = {}, None, []
    for line in body.splitlines():
        m = re.match(r"^## (.+?)\s*$", line)
        if m:
            if name:
                out[name] = "\n".join(buf).strip("\n")
            name, buf = m.group(1), []
        elif name:
            buf.append(line)
    if name:
        out[name] = "\n".join(buf).strip("\n")
    return out


def bullets(text):
    """Top-level bullets, each with its continuation lines folded in."""
    out = []
    for line in (text or "").splitlines():
        if line.startswith("- "):
            out.append(line)
        elif out and line.strip() and line.startswith((" ", "\t")):
            out[-1] += "\n" + line
    return out


def empty(text):
    return not text or bool(NONE_RE.match(text.strip()))


def parse_sources(text, kind):
    out = []
    for b in bullets(text):
        first = b.split("\n", 1)[0]
        m, p = LINK_RE.match(first), PATH_RE.match(first)
        if m:
            rest = m["rest"].strip()
            note = rest.split("·", 1)[1].strip() if "·" in rest else re.sub(r"^[—–:-]\s*", "", rest)
            out.append({"kind": kind, "title": m["title"], "url": m["url"], "note": note})
        elif p:
            path, line = p["path"], None
            lm = re.match(r"^(.*?):(\d+)(?:-\d+)?$", path)
            if lm:
                path, line = lm.group(1), int(lm.group(2))
            out.append({"kind": kind, "title": p["path"], "path": path, "line": line, "note": (p["note"] or "").strip()})
        else:
            out.append({"kind": kind, "title": first[2:].strip(), "note": "", "bad": True})
    return out


def parse_research(path):
    with open(path, encoding="utf-8") as f:
        text = f.read()
    meta, body = front_matter(text)
    secs = sections(body)
    title = re.search(r"^# (.+)$", body, re.M)
    questions = []
    if not empty(secs.get("Open questions")):
        for b in bullets(secs.get("Open questions")):
            q, _, rec = b[2:].partition("➡️")
            questions.append({"q": q.strip(), "rec": rec.strip()})
    decisions = [] if empty(secs.get("Decisions")) else [b[2:].strip() for b in bullets(secs.get("Decisions"))]
    tickets = T.parse("## Tickets\n" + secs.get("Tickets", "")) if "Tickets" in secs else []
    ids = {t["id"] for t in tickets}
    for t in tickets:
        t["unblocks"] = [u["id"] for u in tickets if t["id"] in u["depends"]]
        t["depends"] = [d for d in t["depends"] if d in ids] + [d for d in t["depends"] if d not in ids]
    return {"meta": meta, "title": meta.get("title") or (title.group(1).strip() if title else os.path.basename(os.path.dirname(path))),
            "sections": secs, "questions": questions, "decisions": decisions, "tickets": tickets,
            "sources": parse_sources(secs.get("External sources"), "external")
            + parse_sources(secs.get("Internal sources"), "internal")}


def ticket_problems(tickets):
    """The ticket board's own rules (ids, fields, statuses, dependencies, cycles)."""
    problems, ids, seen = [], {t["id"] for t in tickets}, set()
    for t in tickets:
        if t["id"] in seen:
            problems.append(f"{t['id']}: the id is used twice")
        seen.add(t["id"])
        for key in ("status", "depends on", "do", "accept"):
            if key not in t["fields"]:
                problems.append(f"{t['id']}: no `- **{key.capitalize()}**:` line")
        if t["status"] not in ("todo", "in progress", "in review", "done"):
            problems.append(f"{t['id']}: status `{t['status']}` isn't one of todo, in progress, in review, done")
        for d in t["depends"]:
            if d not in ids:
                problems.append(f"{t['id']}: depends on {d}, which isn't in the research")
    needs, state = {t["id"]: [d for d in t["depends"] if d in ids] for t in tickets}, {}

    def visit(n, path=()):
        if state.get(n):
            return
        if n in path:
            problems.append("dependency cycle: " + " → ".join(path[path.index(n):] + (n,)))
            return
        for d in needs.get(n, []):
            visit(d, path + (n,))
        state[n] = True

    for t in tickets:
        visit(t["id"])
    return problems


def check(path):
    if not os.path.isfile(path):
        return [f"No file at {path}"]
    r = parse_research(path)
    problems = []
    for k in ("title", "stage", "created"):
        if not r["meta"].get(k):
            problems.append(f"front matter: `{k}` is missing")
    if r["meta"].get("stage") and r["meta"]["stage"] not in STAGES:
        problems.append(f"front matter: stage must be one of {', '.join(STAGES[:-1])}")
    if r["meta"].get("repo") and not os.path.isdir(os.path.expanduser(r["meta"]["repo"])):
        problems.append(f"front matter: repo {r['meta']['repo']} doesn't exist")
    for s in SECTIONS:
        if s not in r["sections"]:
            problems.append(f"section `## {s}` is missing (write `None.` if it has nothing yet)")
    extra = [s for s in r["sections"] if s not in SECTIONS]
    if extra:
        problems.append("unknown sections: " + ", ".join(f"`## {s}`" for s in extra))
    order = [s for s in r["sections"] if s in SECTIONS]
    if order != [s for s in SECTIONS if s in order]:
        problems.append("sections are out of order: " + ", ".join(SECTIONS))
    for q in r["questions"]:
        if not q["rec"]:
            problems.append(f"Open questions: no ➡️ recommended answer: {q['q'][:70]}")
    for s in r["sources"]:
        if s.get("bad"):
            problems.append(f"{s['kind'].capitalize()} sources: not \"- [Title](url) · why\" or \"- `path` · why\": "
                            f"{s['title'][:70]}")
    problems += ticket_problems(r["tickets"])
    if r["meta"].get("stage") in ("ready", "signed off") and not r["tickets"]:
        problems.append("stage is ready, but there are no tickets")
    return problems


def research_dir_arg(arg):
    d = os.path.expanduser(arg)
    if os.path.isfile(d):
        d = os.path.dirname(d)
    if not os.path.isfile(os.path.join(d, "research.md")):
        sys.exit(f"No research.md in {d}.")
    return d


# ---- chat.md ----

def read_chat(d):
    path = os.path.join(d, "chat.md")
    if not os.path.isfile(path):
        return []
    with open(path, encoding="utf-8") as f:
        text = f.read()
    marks = list(MSG_RE.finditer(text))
    out = []
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        body = re.sub(r"^\*\*(you|researcher)\*\* · [^\n]*\n\n?", "", text[m.end():end].strip("\n"))
        out.append({"who": m.group(1), "when": m.group(2), "text": body.strip()})
    return out


def append_chat(d, who, text, title=""):
    path = os.path.join(d, "chat.md")
    new = not os.path.isfile(path)
    when = now()
    with open(path, "a", encoding="utf-8") as f:
        if new:
            f.write(f"# Research chat: {title}\n\n")
        f.write(f"<!-- msg: {who} · {when} -->\n**{who}** · {when}\n\n{text.strip()}\n\n")


# ---- commands ----

def slugify(title):
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:48].strip("-") or "research"


def cmd_new(title, idea, as_json):
    title = title.strip()
    if not title:
        sys.exit("Give the research a short title.")
    base = slugify(title)
    slug, n = base, 2
    while os.path.exists(os.path.join(RESEARCH_DIR, slug)) or os.path.exists(os.path.join(PLANS_DIR, slug + ".md")):
        slug, n = f"{base}-{n}", n + 1
    d = os.path.join(RESEARCH_DIR, slug)
    os.makedirs(os.path.join(d, "notes"), exist_ok=True)
    path = os.path.join(d, "research.md")
    idea = " ".join((idea or title).split())
    stub = "\n\n".join(f"## {s}\n\nNot yet." for s in SECTIONS)
    with open(path, "w", encoding="utf-8") as f:
        f.write(f"---\ntitle: {title}\nidea: {idea}\nstage: research\ncreated: {now()}\nupdated: {now()}\n---\n\n"
                f"# {title}\n\n{stub}\n")
    print(json.dumps({"dir": d, "path": path}) if as_json else path)


def cmd_list():
    out = []
    for p in glob.glob(os.path.join(RESEARCH_DIR, "*", "research.md")):
        try:
            r = parse_research(p)
        except OSError:
            continue
        d = os.path.dirname(p)
        out.append({"path": p, "dir": d, "title": r["title"], "stage": r["meta"].get("stage") or "research",
                     "idea": r["meta"].get("idea"), "questions": len(r["questions"]), "tickets": len(r["tickets"]),
                     "plan": r["meta"].get("plan"),
                     "mtime": max(os.path.getmtime(f) for f in glob.glob(os.path.join(d, "*.md")))})
    out.sort(key=lambda x: -x["mtime"])
    print(json.dumps({"dir": RESEARCH_DIR, "research": out}))


def plan_path_for(d):
    return os.path.join(PLANS_DIR, os.path.basename(d.rstrip("/")) + ".md")


def cmd_data(d):
    r = parse_research(os.path.join(d, "research.md"))
    plan = plan_path_for(d)
    state = None
    if os.path.isfile(plan):
        with open(plan, encoding="utf-8") as f:
            ts = T.parse(f.read())
        state = {"path": plan, "tickets": len(ts), "done": sum(t["status"] == "done" for t in ts),
                 "started": sum(t["status"] != "todo" for t in ts)}
    for t in r["tickets"]:
        t.pop("fields", None)
    r.update(dir=d, chat=read_chat(d), plan=state, busy=busy(d), problems=check(os.path.join(d, "research.md")),
             notes=sorted(home(p) for p in glob.glob(os.path.join(d, "notes", "*.md"))))
    print(json.dumps(r))


def researcher_role(d, r):
    m = r["meta"]
    repo = f" The idea is about the code in {m['repo']}." if m.get("repo") else ""
    return f"""You are the researcher for one idea, talking with the user in the Neovim research board. You research it thoroughly, grill the user one question at a time until every decision is settled, and shape it into a plan of tickets that the ticket board's Coordinator and task agents will build.

The idea: "{r['title']}" ({m.get('idea') or 'see research.md'}).{repo}
Your folder is {d}: research.md is the living document the board shows, notes/ is for your longer notes. Never edit chat.md: the board writes it.
Your method and research.md's exact format are in {SKILL}: read it at the start of a session and follow it. Validate after every change with `python3 {os.path.realpath(__file__)} check {os.path.join(d, 'research.md')}`. Run each shell command on its own (no `cd`, `&&` or pipes): only single read-only commands are allowed.

Tools:
- Online: WebSearch and WebFetch. Prefer primary sources (docs, specs, papers, the project's own repo).
- Internal: the user's code in {home(CODE_DIR)} (Read, Grep, Glob, `git -C <repo> log/show`), plans in ~/notes/plans, earlier research in {home(RESEARCH_DIR)}, the past learnings and retros through the search_learnings tool, and the user's GitHub through `gh search` / `gh repo view` / `gh issue view`.
- Facts are yours to find, never the user's to supply. Decisions are the user's: one question per reply, the first in Open questions, with your recommended answer, worded so that "yes" accepts it.

Every reply:
- Update research.md first: every section the turn affects, and `updated:` (from `date '+%Y-%m-%d %H:%M'`).
- Then answer in the chat: what you found or changed, in a few lines, then the next question (if any) in the skill's ❓/➡️ form.
- Keep it short and concrete. Cite sources by name.

Never write outside {d}, never change code or other notes, never post anything online, and never set `stage: signed off` or write the plan in ~/notes/plans: the user signs off on the board."""


def run_researcher(d, r, message):
    role = researcher_role(d, r)
    state_path = os.path.join(d, ".session.json")
    try:
        with open(state_path, encoding="utf-8") as f:
            state = json.load(f)
    except (OSError, ValueError):
        state = {}
    role_hash = hashlib.sha1(role.encode()).hexdigest()[:12]
    session = state.get("session")
    prompt = message
    if session and state.get("role") != role_hash:  # a resumed session keeps its first system prompt
        prompt = f"[Your instructions changed; from now on they are:]\n{role}\n\n[The user's message:]\n{message}"
    real, absd = os.path.realpath(d), os.path.abspath(d)
    me = os.path.realpath(__file__)
    allowed = ["Read", "Grep", "Glob", "WebSearch", "WebFetch", "mcp__notes-search__search_learnings",
               f"Edit(/{real}/**)", f"Write(/{real}/**)", f"Edit(/{absd}/**)", f"Write(/{absd}/**)",
               f"Bash(python3 {me} check *)", "Bash(python3 ~/.config/research/research.py check *)",
               f"Bash(python3 {os.path.expanduser('~/.config/research/research.py')} check *)", "Bash(date*)",
               "Bash(git -C * log*)", "Bash(git -C * show*)", "Bash(git -C * diff*)", "Bash(git -C * blame*)",
               "Bash(git -C * ls-files*)", "Bash(git -C * grep*)", "Bash(git log*)", "Bash(git show*)",
               "Bash(gh search *)", "Bash(gh repo view*)", "Bash(gh repo list*)", "Bash(gh issue view*)",
               "Bash(gh issue list*)", "Bash(gh pr view*)", "Bash(gh pr list*)",
               "Bash(ls*)", "Bash(cat *)", "Bash(head *)", "Bash(tail *)", "Bash(grep *)", "Bash(rg *)",
               "Bash(wc *)", "Bash(find *)", "Bash(tree *)", "Bash(sed -n *)"]
    dirs = [x for x in dict.fromkeys([d, CODE_DIR, os.path.expanduser("~/notes"), os.path.dirname(SKILL)])
            if os.path.isdir(x)]
    if r["meta"].get("repo") and os.path.isdir(os.path.expanduser(r["meta"]["repo"])):
        dirs.append(os.path.expanduser(r["meta"]["repo"]))
    cmd = [CLAUDE, "-p", "--output-format", "json", "--permission-mode", "dontAsk",
           "--tools", "Read,Grep,Glob,Edit,Write,Bash,WebSearch,WebFetch", "--allowedTools", ",".join(allowed),
           "--append-system-prompt", role]
    if session:
        cmd += ["--resume", session]
    cmd += ["--add-dir", *dirs]
    try:
        res = subprocess.run(cmd, input=prompt, capture_output=True, text=True, cwd=d, timeout=2400)
    except FileNotFoundError:
        sys.exit(f"{CLAUDE} (Claude Code) isn't installed, or not on PATH.")
    except subprocess.TimeoutExpired:
        sys.exit("The researcher took longer than 40 minutes; ask it to continue.")
    try:
        data = json.loads(res.stdout)
    except ValueError:
        err = [ln for ln in res.stderr.splitlines() if ln.strip()]
        sys.exit("The researcher failed: " + (" ".join(err[-3:]) or f"exit {res.returncode}"))
    if data.get("is_error") or not data.get("result"):
        if session and "session" in str(data.get("result", "")).lower():
            state.pop("session", None)
            with open(state_path, "w", encoding="utf-8") as f:
                json.dump(state, f)
            return run_researcher(d, r, message)  # the old session is gone: start a new one
        sys.exit("The researcher failed: " + str(data.get("result") or data.get("subtype") or "no reply"))
    state.update(session=data.get("session_id") or session, role=role_hash)
    with open(state_path, "w", encoding="utf-8") as f:
        json.dump(state, f)
    return data["result"].strip()


def busy(d):
    """The researcher's turn in progress, if any: {pid, started, shown}."""
    try:
        with open(os.path.join(d, ".busy"), encoding="utf-8") as f:
            b = json.load(f)
        os.kill(int(b["pid"]), 0)
        return b
    except (OSError, ValueError, KeyError, TypeError):
        return None


def cmd_ask(d, message, shown=None):
    if not message.strip():
        sys.exit("Nothing to ask.")
    b = busy(d)
    if b:
        sys.exit(f"The researcher is still working on: {b.get('shown', '')[:80]}")
    lock = os.path.join(d, ".busy")
    with open(lock, "w", encoding="utf-8") as f:
        json.dump({"pid": os.getpid(), "started": time.time(), "shown": shown or message}, f)
    try:
        ask_turn(d, message, shown)
    finally:
        try:
            os.remove(lock)
        except OSError:
            pass


def ask_turn(d, message, shown):
    path = os.path.join(d, "research.md")
    r = parse_research(path)
    if r["meta"].get("stage") == "signed off":
        set_meta(path, stage="ready")  # a change after sign-off: the plan has to be signed off again
        r = parse_research(path)
    before = dict(r["sections"])
    append_chat(d, "you", shown or message, r["title"])
    reply = run_researcher(d, r, message)
    append_chat(d, "researcher", reply, r["title"])
    after = parse_research(path)["sections"]
    changed = [s for s in SECTIONS if before.get(s) != after.get(s)]
    print(json.dumps({"reply": reply, "changed": changed}))


def plan_text(d, r):
    m, s = r["meta"], r["sections"]
    fm = [f"title: {r['title']}"]
    for k in ("repo", "merge", "merge_method"):
        if m.get(k):
            fm.append(f"{k}: {m[k]}")
    fm += [f"created: {time.strftime('%Y-%m-%d')}", f"research: {home(os.path.join(d, 'research.md'))}"]
    ctx = [f"- **Problem:** {' '.join(s.get('Problem', '').split())}"]
    sol = bullets(s.get("Solution"))
    if sol:
        ctx.append("- **Solution:**")
        ctx += ["  " + line for b in sol for line in b.split("\n")]
    ctx += [f"- {x}" for x in r["decisions"]]
    ctx.append(f"- **Research:** `{home(os.path.join(d, 'research.md'))}` has the sources (online and internal), "
               "the full reasoning and the conversation behind every decision.")
    tickets = s.get("Tickets", "").strip()
    return ("---\n" + "\n".join(fm) + "\n---\n\n" + f"# {r['title']}\n\n## Goal\n\n{s.get('Goal', '').strip()}\n\n"
            + "## Context\n\n" + "\n".join(ctx) + f"\n\n## Tickets\n\n{tickets}\n")


def cmd_signoff(d, force):
    path = os.path.join(d, "research.md")
    r = parse_research(path)
    problems = check(path)
    if not r["tickets"]:
        problems.append("there are no tickets yet: have the researcher draft them (D)")
    if problems:
        sys.exit("Not signed off:\n- " + "\n- ".join(dict.fromkeys(problems)))
    if r["questions"] and not force:
        print(json.dumps({"needs_force": True, "questions": len(r["questions"]),
                          "first": r["questions"][0]["q"]}))
        return
    plan = plan_path_for(d)
    if os.path.isfile(plan):
        with open(plan, encoding="utf-8") as f:
            old = f.read()
        if front_matter(old)[0].get("research") != home(path):
            sys.exit(f"Not signed off: {home(plan)} already exists and didn't come from this research.")
        started = [t["id"] for t in T.parse(old) if t["status"] != "todo"]
        if started:
            sys.exit(f"Not signed off: the plan is already being worked on ({', '.join(started)} started). Change it "
                     "through the ticket board's Coordinator instead.")
    text = plan_text(d, r)
    if ticket_problems(T.parse(text)):
        sys.exit("Not signed off: the plan's tickets don't parse:\n- " + "\n- ".join(ticket_problems(T.parse(text))))
    os.makedirs(PLANS_DIR, exist_ok=True)
    if os.path.isfile(plan):
        shutil.copy(plan, os.path.join(d, "notes", f"plan-before-{time.strftime('%Y%m%d-%H%M%S')}.md"))
    with open(plan, "w", encoding="utf-8") as f:
        f.write(text)
    check_out = ""
    board = os.path.expanduser("~/.config/tickets/board.py")
    if os.path.isfile(board):
        res = subprocess.run([sys.executable, board, "check", "--plan", plan], capture_output=True, text=True)
        check_out = (res.stdout + res.stderr).strip()
        if res.returncode:
            sys.exit(f"The plan was written to {home(plan)}, but the ticket board's check fails:\n{check_out}")
    set_meta(path, stage="signed off", plan=home(plan), signed_off=now(), updated=now())
    append_chat(d, "you", f"Signed off: the plan is {home(plan)} ({len(r['tickets'])} tickets"
                + (f", {len(r['questions'])} questions left open" if r["questions"] else "") + ").", r["title"])
    print(json.dumps({"plan": plan, "tickets": len(r["tickets"]), "open_questions": len(r["questions"]),
                      "check": check_out}))


def main(argv):
    cmd, rest = (argv[0] if argv else ""), argv[1:]
    if cmd == "new" and rest:
        idea = rest[rest.index("--idea") + 1] if "--idea" in rest[:-1] else ""
        cmd_new(rest[0], idea, "--json" in rest)
    elif cmd == "check" and rest:
        problems = check(os.path.expanduser(rest[0]))
        if problems:
            print("\n".join("✗ " + p for p in problems))
            sys.exit(1)
        print("✓ no problems")
    elif cmd == "list":
        cmd_list()
    elif cmd == "data" and rest:
        cmd_data(research_dir_arg(rest[0]))
    elif cmd == "ask" and rest:
        shown = rest[rest.index("--shown") + 1] if "--shown" in rest[:-1] else None
        cmd_ask(research_dir_arg(rest[0]), sys.stdin.read(), shown)
    elif cmd == "signoff" and rest:
        cmd_signoff(research_dir_arg(rest[0]), "--force" in rest)
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
