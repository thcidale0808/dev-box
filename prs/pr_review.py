#!/usr/bin/env python3
"""Backend of the PR review board (Neovim, Space fp) and helper for the pr-review skill.

Each review lives in its own folder, $PR_REVIEWS_DIR/<owner>-<repo>-<number>/ (default ~/notes/pr-reviews):
  review.md      the analysis, written by the pr-review skill (format: skills/pr-review/SKILL.md)
  chat.md        the conversation with the PR expert, appended as you talk
  .session.json  the expert's Claude Code session (internal)

  pr_review.py path <PR url>             the review folder for a PR (created if needed): where review.md goes
  pr_review.py find-local <owner/repo>   a local clone of that repo, searched in $PR_CODE_DIRS (default ~/code)
  pr_review.py check <review.md>         validate the format the board reads
  pr_review.py list                      every review (JSON), most recent first
  pr_review.py data <dir>                one review, parsed (JSON)
  pr_review.py status <dir>              the PR's current head and state, from GitHub or GitLab (JSON)
  pr_review.py checkout <dir>            check the PR out in its own worktree, <clone>-reviews/pr-<n> (JSON)
  pr_review.py ask <dir> [--shown T] [--comment path:line]
                                         one turn with the PR expert (Claude Code); message on stdin (JSON);
                                         T is what the chat shows; --comment: the turn belongs to that comment's thread
  pr_review.py comment-status <dir> <path:line> open|post|dropped   set a comment's status (post: marked to post)
  pr_review.py post <dir>                post every comment marked to post, as one review on the PR (GitHub;
                                         one discussion each on GitLab); only the inline comments, unless a
                                         review message comes on stdin (JSON)

A comment's discussion is kept in threads/<path>-<line>.md, with its status (open, post, dropped, posted)
and, once posted, its link.
"""
import glob
import hashlib
import json
import os
import re
import subprocess
import sys
import time

REVIEWS_DIR = os.path.expanduser(os.environ.get("PR_REVIEWS_DIR") or "~/notes/pr-reviews")
CODE_DIRS = [os.path.expanduser(p) for p in (os.environ.get("PR_CODE_DIRS") or "~/code").split(":") if p]
CLAUDE = os.environ.get("PR_EXPERT_AGENT") or "claude"
SECTIONS = ["Summary", "Goal", "What changed", "History", "Files", "Risks", "Questions", "Verdict"]
ORDER = ["Summary", "Goal", "What changed", "History", "Files", "Comments", "Risks", "Questions", "Verdict"]  # Comments: optional
COMMENT_RE = re.compile(r"^- `(?P<path>[^`]+?):(?P<line>\d+)(?:-(?P<end>\d+))?` · (?P<text>.+)$")
KINDS = ("bug", "risk", "question", "nit", "good")
REQUIRED_META = ["title", "url", "provider", "repo", "number", "base", "head", "head_sha"]
VERDICTS = ["Approve", "Request changes", "Comment"]
FILE_RE = re.compile(r"^- `(?P<path>[^`]+)` · \+(?P<add>\d+) [−-](?P<del>\d+)(?: · (?P<note>.*))?$")
VERDICT_RE = re.compile(r"^\*\*(Approve|Request changes|Comment)\*\*(?:\s*[—–-]\s*(.*))?$")
MSG_RE = re.compile(r"^<!-- msg: (you|expert) · ([^>]*?) -->$", re.M)


# ---- PR urls and folders ----

def parse_url(url):
    """{provider, host, repo, number, url} from a GitHub PR or GitLab MR url."""
    url = url.strip().rstrip("/")
    m = re.match(r"https?://(github\.com)/([^/]+/[^/]+)/pull/(\d+)", url)
    if m:
        return {"provider": "github", "host": m.group(1), "repo": m.group(2), "number": int(m.group(3)),
                "url": f"https://{m.group(1)}/{m.group(2)}/pull/{m.group(3)}"}
    m = re.match(r"https?://([^/]+)/(.+?)/-/merge_requests/(\d+)", url)
    if m:
        return {"provider": "gitlab", "host": m.group(1), "repo": m.group(2), "number": int(m.group(3)),
                "url": f"https://{m.group(1)}/{m.group(2)}/-/merge_requests/{m.group(3)}"}
    sys.exit(f"Not a GitHub pull request or GitLab merge request url: {url}")


def review_dir_for(info):
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", f"{info['repo'].replace('/', '-')}-{info['number']}").strip("-").lower()
    return os.path.join(REVIEWS_DIR, slug)


def find_local(repo):
    """A local clone whose remote points at <repo> (owner/name), or None."""
    want = repo.lower().removesuffix(".git")
    candidates = []
    for base in CODE_DIRS:
        for d in [base] + sorted(glob.glob(os.path.join(base, "*"))) + sorted(glob.glob(os.path.join(base, "*", "*"))):
            if os.path.isdir(os.path.join(d, ".git")):  # a main checkout, not a worktree (.git is a file there)
                candidates.append(d)
    for d in candidates:
        res = subprocess.run(["git", "-C", d, "remote", "-v"], capture_output=True, text=True)
        for line in res.stdout.splitlines():
            parts = line.split()
            if len(parts) > 1:
                u = parts[1].lower().removesuffix(".git")
                if u.endswith("/" + want) or u.endswith(":" + want):
                    return d
    return None


# ---- review.md ----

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


def parse_review(path):
    with open(path, encoding="utf-8") as f:
        text = f.read()
    meta, body = front_matter(text)
    secs = sections(body)
    files, problems = [], []
    for line in (secs.get("Files") or "").splitlines():
        if not line.strip():
            continue
        m = FILE_RE.match(line)
        if m:
            files.append({"path": m["path"], "add": int(m["add"]), "del": int(m["del"]), "note": (m["note"] or "").strip()})
        elif line.startswith("- "):
            problems.append(f"Files: a line isn't \"- `path` · +A −D · note\": {line[:80]}")
    comments = []
    for line in (secs.get("Comments") or "").splitlines():
        if not line.strip() or line.strip().lower() in ("none.", "none"):
            continue
        m = COMMENT_RE.match(line)
        if m:
            text = m["text"].strip()
            k = re.match(r"^\*\*(\w+)\*\*:?\s*", text)
            kind = k.group(1).lower() if k and k.group(1).lower() in KINDS else "note"
            comments.append({"path": m["path"], "line": int(m["line"]), "end": int(m["end"] or m["line"]), "kind": kind,
                             "text": text[k.end():] if k and kind != "note" else text})
        elif line.startswith("- "):
            problems.append(f"Comments: a line isn't \"- `path:line` · comment\": {line[:80]}")
    verdict = {"kind": None, "reason": "", "text": secs.get("Verdict", "")}
    for line in verdict["text"].splitlines():
        m = VERDICT_RE.match(line.strip())
        if m:
            verdict["kind"], verdict["reason"] = m.group(1), (m.group(2) or "").strip()
            break
    title = re.search(r"^# (.+)$", body, re.M)
    return {"meta": meta, "title": meta.get("title") or (title.group(1) if title else os.path.basename(os.path.dirname(path))),
            "sections": secs, "files": files, "comments": comments, "verdict": verdict, "problems": problems}


def check(path):
    if not os.path.isfile(path):
        return [f"No file at {path}"]
    r = parse_review(path)
    problems = list(r["problems"])
    for k in REQUIRED_META:
        if not r["meta"].get(k):
            problems.append(f"front matter: `{k}` is missing")
    if r["meta"].get("provider") not in (None, "github", "gitlab"):
        problems.append("front matter: provider must be github or gitlab")
    for s in SECTIONS:
        if s not in r["sections"]:
            problems.append(f"section `## {s}` is missing")
    extra = [s for s in r["sections"] if s not in ORDER]
    if extra:
        problems.append("unknown sections: " + ", ".join(f"`## {s}`" for s in extra))
    order = [s for s in r["sections"] if s in ORDER]
    if order != [s for s in ORDER if s in order]:
        problems.append("sections are out of order: " + ", ".join(ORDER) + " (Comments is optional)")
    paths = {f["path"] for f in r["files"]}
    for c in r["comments"]:
        if c["path"] not in paths:
            problems.append(f"Comments: {c['path']} isn't one of the changed files in ## Files")
    if not r["files"]:
        problems.append("## Files lists no files")
    if not r["verdict"]["kind"]:
        problems.append("## Verdict must start with a line **Approve**, **Request changes** or **Comment** — <reason>")
    want = os.path.join(review_dir_for(parse_url(r["meta"]["url"])), "review.md") if r["meta"].get("url") else None
    if want and os.path.realpath(path) != os.path.realpath(want):
        problems.append(f"the file should be at {want} (run: pr_review.py path <url>)")
    return problems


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
        body = text[m.end():end].strip("\n")
        body = re.sub(r"^\*\*(you|expert)\*\* · [^\n]*\n\n?", "", body)  # the visible header line
        out.append({"who": m.group(1), "when": m.group(2), "text": body.strip()})
    return out


def append_chat(d, who, text, title=""):
    path = os.path.join(d, "chat.md")
    new = not os.path.isfile(path)
    when = time.strftime("%Y-%m-%d %H:%M")
    with open(path, "a", encoding="utf-8") as f:
        if new:
            f.write(f"# Review chat: {title}\n\n")
        f.write(f"<!-- msg: {who} · {when} -->\n**{who}** · {when}\n\n{text.strip()}\n\n")


# ---- comment threads: threads/<path>-<line>.md ----

def thread_path(d, key):
    return os.path.join(d, "threads", re.sub(r"[^A-Za-z0-9._-]+", "-", key.replace(":", "-")).strip("-") + ".md")


def read_thread(d, key):
    path = thread_path(d, key)
    if not os.path.isfile(path):
        return {"status": "open", "url": None, "messages": []}
    with open(path, encoding="utf-8") as f:
        text = f.read()
    meta, body = front_matter(text)
    marks = list(MSG_RE.finditer(body))
    msgs = []
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(body)
        part = re.sub(r"^\*\*(you|expert)\*\* · [^\n]*\n\n?", "", body[m.end():end].strip("\n"))
        msgs.append({"who": m.group(1), "when": m.group(2), "text": part.strip()})
    return {"status": meta.get("status", "open"), "url": meta.get("url") or None, "posted": meta.get("posted"),
            "messages": msgs}


def write_thread_meta(d, key, **changes):
    path = thread_path(d, key)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    text = open(path, encoding="utf-8").read() if os.path.isfile(path) else ""
    meta, body = front_matter(text)
    meta.setdefault("comment", key)
    meta.setdefault("status", "open")
    meta.update({k: v for k, v in changes.items() if v is not None})
    body = body if body.strip() else f"# Thread: {key}\n\n"
    with open(path, "w", encoding="utf-8") as f:
        f.write("---\n" + "\n".join(f"{k}: {v}" for k, v in meta.items()) + "\n---\n" + body)


def append_thread(d, key, who, text):
    write_thread_meta(d, key)
    when = time.strftime("%Y-%m-%d %H:%M")
    with open(thread_path(d, key), "a", encoding="utf-8") as f:
        f.write(f"<!-- msg: {who} · {when} -->\n**{who}** · {when}\n\n{text.strip()}\n\n")


def find_comment(r, key):
    path, _, line = key.rpartition(":")
    return next((c for c in r["comments"] if c["path"] == path and str(c["line"]) == line), None)


# ---- git ----

def git(repo, *args):
    res = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True)
    return res.returncode, (res.stdout + res.stderr).rstrip()


def local_of(meta):
    p = meta.get("local")
    if p and os.path.isdir(os.path.expanduser(p)):
        return os.path.expanduser(p)
    return find_local(meta.get("repo", "")) if meta.get("repo") else None


def worktree_of(meta, local):
    return os.path.join(local.rstrip("/") + "-reviews", f"pr-{meta.get('number')}") if local else None


def remote_for(local, repo):
    want = repo.lower()
    for line in git(local, "remote", "-v")[1].splitlines():
        parts = line.split()
        if len(parts) > 1 and parts[1].lower().removesuffix(".git").endswith(want):
            return parts[0]
    return "origin"


def review_dir_arg(arg):
    d = os.path.expanduser(arg)
    if os.path.isfile(d):
        d = os.path.dirname(d)
    if not os.path.isfile(os.path.join(d, "review.md")):
        sys.exit(f"No review.md in {d}.")
    return d


# ---- commands ----

def cmd_list():
    out = []
    for p in glob.glob(os.path.join(REVIEWS_DIR, "*", "review.md")):
        try:
            r = parse_review(p)
        except OSError:
            continue
        m = r["meta"]
        out.append({"path": p, "dir": os.path.dirname(p), "title": r["title"], "url": m.get("url"), "repo": m.get("repo"),
                    "number": m.get("number"), "author": m.get("author"), "state": m.get("state"),
                    "verdict": r["verdict"]["kind"], "files": len(r["files"]),
                    "mtime": max(os.path.getmtime(f) for f in glob.glob(os.path.join(os.path.dirname(p), "*.md")))})
    out.sort(key=lambda x: -x["mtime"])
    print(json.dumps({"dir": REVIEWS_DIR, "reviews": out}))


def cmd_data(d):
    r = parse_review(os.path.join(d, "review.md"))
    local = local_of(r["meta"])
    wt = worktree_of(r["meta"], local)
    checked = None
    if wt and os.path.isdir(wt):
        sha = git(wt, "rev-parse", "HEAD")[1]
        checked = {"path": wt, "sha": sha, "current": bool(r["meta"].get("head_sha")) and sha.startswith(r["meta"]["head_sha"][:7]),
                   "dirty": bool(git(wt, "status", "--porcelain", "--untracked-files=no")[1].strip())}
    for c in r["comments"]:
        t = read_thread(d, f"{c['path']}:{c['line']}")
        c.update(status=t["status"], url=t["url"], messages=t["messages"])
    r.update(dir=d, local=local, worktree=checked, chat=read_chat(d),
             base_ref=f"{remote_for(local, r['meta'].get('repo', ''))}/{r['meta'].get('base', 'main')}" if local else None)
    print(json.dumps(r))


def cmd_status(d):
    m = parse_review(os.path.join(d, "review.md"))["meta"]
    if m.get("provider") == "gitlab":
        res = subprocess.run(["glab", "mr", "view", str(m["number"]), "-R", m["repo"], "--output", "json"],
                             capture_output=True, text=True)
        if res.returncode:
            sys.exit((res.stderr or res.stdout).strip() or "glab failed")
        j = json.loads(res.stdout)
        head, state = j.get("sha", ""), j.get("state", "")
    else:
        res = subprocess.run(["gh", "pr", "view", m["url"], "--json", "headRefOid,state,isDraft"], capture_output=True, text=True)
        if res.returncode:
            sys.exit((res.stderr or res.stdout).strip() or "gh failed")
        j = json.loads(res.stdout)
        head, state = j.get("headRefOid", ""), j.get("state", "")
    known = m.get("head_sha", "")
    print(json.dumps({"head": head, "state": state.lower(), "analysed": known,
                      "updated": bool(head and known and not head.startswith(known[:7]) and not known.startswith(head[:7]))}))


def cmd_checkout(d):
    """Fetch the PR's head and check it out (detached) in <clone>-reviews/pr-<n>. Never touches the main checkout."""
    m = parse_review(os.path.join(d, "review.md"))["meta"]
    local = local_of(m)
    if not local:
        sys.exit(f"No local clone of {m.get('repo')} in {', '.join(CODE_DIRS)}. Clone it there (or set `local:` "
                 "in review.md), then try again.")
    remote = remote_for(local, m["repo"])
    ref = f"merge-requests/{m['number']}/head" if m.get("provider") == "gitlab" else f"pull/{m['number']}/head"
    code, out = git(local, "fetch", "--quiet", remote, ref)
    if code:
        sys.exit(f"Couldn't fetch {ref} from {remote}: {out}")
    sha = git(local, "rev-parse", "FETCH_HEAD")[1]
    git(local, "fetch", "--quiet", remote, m.get("base", "main"))  # so the diff base is current
    wt = worktree_of(m, local)
    if os.path.isdir(wt):
        if git(wt, "status", "--porcelain", "--untracked-files=no")[1].strip():
            sys.exit(f"The review worktree {wt} has local changes; not updating it.")
        code, out = git(wt, "checkout", "--quiet", "--detach", sha)
    else:
        os.makedirs(os.path.dirname(wt), exist_ok=True)
        code, out = git(local, "worktree", "add", "--quiet", "--detach", wt, sha)
    if code:
        sys.exit(f"Couldn't check out the PR in {wt}: {out}")
    print(json.dumps({"worktree": wt, "sha": sha, "base_ref": f"{remote}/{m.get('base', 'main')}",
                      "current": sha.startswith(m.get("head_sha", "")[:7]) if m.get("head_sha") else False}))


def expert_role(d, r, local, wt):
    m = r["meta"]
    where = (f"The PR is checked out (detached at its head) in {wt}, your working directory; the repo's main clone is "
             f"{local}." if wt else (f"The repo's local clone is {local} (not on the PR's branch: read the PR's code "
                                     "with gh/glab or `git show`)." if local else "There's no local clone: read the PR "
                                     "with gh/glab."))
    cli = (f"glab mr view {m.get('number')} -R {m.get('repo')}" if m.get("provider") == "gitlab"
           else f"gh pr view {m.get('url')}")
    return f"""You are the expert reviewer for one pull request, talking with the human who is reviewing it in a Neovim board. Your job is to give them as much context as they need with as little effort as possible.

The PR: {m.get('title')} ({m.get('url')}), {m.get('repo')}, base {m.get('base')} ← head {m.get('head')}.
The analysis is {os.path.join(d, 'review.md')}: read it first. {where}
Read the PR with `{cli}` (add --comments for the discussion), its diff with `gh pr diff` / `glab mr diff`, and the code with Read, Grep and git (`git -C <dir> log/show/diff/blame`).

How to answer: very concise, it's read in a narrow chat pane. Hard limit: 5 lines in total, unless the user asks for detail. For example:
    Mostly: 3 of 4 comments are fixed in ae69408.
    - insert.py:137 — fixed, bounds come from Part.write
    - insert.py:140 — fixed
    - system.py:268 — fixed, null written on deactivation
    - system.py:294 — still open: stats silently dropped
- At most 5 short lines, unless the user asks for detail. Lead with the answer (yes/no, the verdict, what changed) in the first line.
- A list only when listing several items: one line each, at most about 10 words: `path:line` — the point. No headings, no bold labels, no explanations of why unless asked.
- Leave out what wasn't asked: no recap of the question, no extra findings, no caveats about what you couldn't run or haven't updated, no closing summary or offers. The user asks for more when they want it.
- Point at `path:line` instead of quoting code; quote at most one line when it matters.
- Separate facts from judgement only when it matters, and say how sure you are in a word ("sure", "likely").
- When asked about history, find the earlier commits and PRs that touched the same code and say why they matter.
- You can't run the PR's code or tests (it may come from someone else's fork): reason from the code, and say what a test run would settle.

The analysis file: when the user asks you to update the analysis or the verdict, or the PR has new commits, edit review.md with the Edit tool. Keep its format exactly (front matter; sections Summary, Goal, What changed, History, Files, Comments (optional), Risks, Questions, Verdict; file lines "- `path` · +A −D · note"; inline comments "- `path:line` · **bug|risk|question|nit|good** text", at a line of the PR's version of the file: they show inline in the user's diff, so add one there when asked to comment on code; the verdict's first line **Approve**, **Request changes** or **Comment** — reason). Update head_sha in the front matter when you analyse new commits. After an edit, say what you changed in one line ("Updated review.md: …"), nothing more.

Never post anything to GitHub or GitLab (no comments, reviews, approvals or merges), and never change the code: that's the human's call; they mark comments and post them from the board once you've agreed on them. You can only read, and edit review.md."""


def run_expert(d, r, message):
    local = local_of(r["meta"])
    wt = worktree_of(r["meta"], local)
    wt = wt if wt and os.path.isdir(wt) else None
    role = expert_role(d, r, local, wt)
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
    review = os.path.join(d, "review.md")
    allowed = ["Read", "Grep", "Glob", f"Edit(/{os.path.realpath(review)})", f"Edit(/{os.path.abspath(review)})",
               "Bash(git log*)", "Bash(git show*)", "Bash(git diff*)", "Bash(git blame*)", "Bash(git status*)",
               "Bash(git rev-parse*)", "Bash(git merge-base*)", "Bash(git branch --list*)", "Bash(git ls-files*)",
               "Bash(git -C * log*)", "Bash(git -C * show*)", "Bash(git -C * diff*)", "Bash(git -C * blame*)",
               "Bash(git -C * status*)", "Bash(git -C * rev-parse*)", "Bash(git -C * merge-base*)", "Bash(git -C * ls-files*)",
               "Bash(git fetch*)", "Bash(git -C * fetch*)", "Bash(git log*)", "Bash(git -C * cat-file*)",
               "Bash(gh pr view*)", "Bash(gh pr diff*)", "Bash(gh pr checks*)", "Bash(gh pr list*)", "Bash(gh issue view*)",
               "Bash(glab mr view*)", "Bash(glab mr diff*)", "Bash(glab mr list*)", "Bash(glab issue view*)",
               "Bash(cat *)", "Bash(head *)", "Bash(tail *)", "Bash(grep *)", "Bash(rg *)", "Bash(wc *)", "Bash(ls*)",
               "Bash(find *)", "Bash(sed -n *)", "Bash(awk *)"]
    dirs = [x for x in {d, local, wt} if x]
    cmd = [CLAUDE, "-p", "--output-format", "json", "--permission-mode", "dontAsk",
           "--tools", "Read,Grep,Glob,Edit,Bash", "--allowedTools", ",".join(allowed),
           "--append-system-prompt", role]
    if session:
        cmd += ["--resume", session]
    cmd += ["--add-dir", *dirs]
    try:
        res = subprocess.run(cmd, input=prompt, capture_output=True, text=True, cwd=wt or local or d, timeout=900)
    except FileNotFoundError:
        sys.exit(f"{CLAUDE} (Claude Code) isn't installed, or not on PATH.")
    except subprocess.TimeoutExpired:
        sys.exit("The expert took longer than 15 minutes; try again.")
    try:
        data = json.loads(res.stdout)
    except ValueError:
        err = [ln for ln in res.stderr.splitlines() if ln.strip()]
        sys.exit("The expert failed: " + (" ".join(err[-3:]) or f"exit {res.returncode}"))
    if data.get("is_error") or not data.get("result"):
        if session and "session" in str(data.get("result", "")).lower():
            state.pop("session", None)
            with open(state_path, "w", encoding="utf-8") as f:
                json.dump(state, f)
            return run_expert(d, r, message)  # the old session is gone: start a new one
        sys.exit("The expert failed: " + str(data.get("result") or data.get("subtype") or "no reply"))
    state.update(session=data.get("session_id") or session, role=role_hash)
    with open(state_path, "w", encoding="utf-8") as f:
        json.dump(state, f)
    return data["result"].strip()


def cmd_ask(d, message, shown=None, comment=None):
    if not message.strip():
        sys.exit("Nothing to ask.")
    review = os.path.join(d, "review.md")
    r = parse_review(review)
    before = os.path.getmtime(review)
    if comment:
        c = find_comment(r, comment)
        if not c:
            sys.exit(f"No comment at {comment} in review.md.")
        status = read_thread(d, comment)["status"]
        prompt = (f"[Thread about your {c['kind']} comment at {comment}, status {status}: \"{c['text']}\"]\n"
                  f"{message}\n\nHelp me reach a decision on this comment: keep it, reword it (edit its line in "
                  "## Comments of review.md, keeping `path:line` and the **kind**), or drop it. If we agree on "
                  "wording, make the edit and say so in one line. Answer in at most 3 short lines. It's posted to the PR only "
                  "if I mark it and post from the board.")
        append_thread(d, comment, "you", shown or message)
        reply = run_expert(d, r, prompt)
        append_thread(d, comment, "expert", reply)
    else:
        append_chat(d, "you", shown or message, r["title"])
        reply = run_expert(d, r, message)
        append_chat(d, "expert", reply, r["title"])
    print(json.dumps({"reply": reply, "review_updated": os.path.getmtime(review) != before}))


def post_body(c):
    label = {"bug": "Bug", "risk": "Risk", "question": "Question", "nit": "Nit", "good": "Nice"}.get(c["kind"])
    return (f"**{label}:** " if label else "") + c["text"]


def cmd_post(d, message):
    """Post every comment marked to post, at the analysed head commit: one review on GitHub (one notification),
    one discussion per comment on GitLab."""
    r = parse_review(os.path.join(d, "review.md"))
    m = r["meta"]
    marked = [c for c in r["comments"] if read_thread(d, f"{c['path']}:{c['line']}")["status"] == "post"]
    if not marked:
        sys.exit("No comments are marked to post.")
    sha = m.get("head_sha", "")
    posted = []
    if m.get("provider") == "gitlab":
        res = subprocess.run(["glab", "mr", "view", str(m["number"]), "-R", m["repo"], "--output", "json"],
                             capture_output=True, text=True)
        if res.returncode:
            sys.exit((res.stderr or res.stdout).strip() or "glab failed")
        refs = json.loads(res.stdout).get("diff_refs") or {}
        project = m["repo"].replace("/", "%2F")
        for c in marked:
            args = ["glab", "api", "-X", "POST", f"projects/{project}/merge_requests/{m['number']}/discussions",
                    "-f", f"body={post_body(c)}", "-f", "position[position_type]=text",
                    "-f", f"position[base_sha]={refs.get('base_sha', '')}",
                    "-f", f"position[start_sha]={refs.get('start_sha', '')}",
                    "-f", f"position[head_sha]={sha or refs.get('head_sha', '')}", "-f", f"position[new_path]={c['path']}",
                    "-f", f"position[old_path]={c['path']}", "-f", f"position[new_line]={c['end']}"]
            res = subprocess.run(args, capture_output=True, text=True)
            if res.returncode:
                sys.exit(f"Posted {len(posted)} of {len(marked)}; {c['path']}:{c['line']} failed: "
                         + ((res.stderr or res.stdout).strip() or f"exit {res.returncode}"))
            out = json.loads(res.stdout or "{}")
            note = (out.get("notes") or [{}])[0].get("id")
            posted.append((c, f"{m['url']}#note_{note}" if note else m["url"]))
        if message.strip():
            subprocess.run(["glab", "mr", "note", str(m["number"]), "-R", m["repo"], "-m", message.strip()],
                           capture_output=True, text=True)
        review_url = m["url"]
    else:
        comments = []
        for c in marked:
            x = {"path": c["path"], "line": c["end"], "side": "RIGHT", "body": post_body(c)}
            if c["end"] != c["line"]:
                x.update(start_line=c["line"], start_side="RIGHT")
            comments.append(x)
        # one review holding only the inline comments: no summary comment unless a message is given
        payload = {"commit_id": sha, "event": "COMMENT", "comments": comments}
        if message.strip():
            payload["body"] = message.strip()
        res = subprocess.run(["gh", "api", "-X", "POST", f"repos/{m['repo']}/pulls/{m['number']}/reviews",
                              "--input", "-"], input=json.dumps(payload), capture_output=True, text=True)
        if res.returncode == 0:
            review_url = json.loads(res.stdout or "{}").get("html_url") or m["url"]
            posted = [(c, review_url) for c in marked]
        elif "body" in (res.stderr + res.stdout).lower() and not message.strip():
            # GitHub wants a body on this review: post each comment on its own line instead, still no summary
            for c, x in zip(marked, comments):
                args = ["gh", "api", "-X", "POST", f"repos/{m['repo']}/pulls/{m['number']}/comments",
                        "-f", f"body={x['body']}", "-f", f"commit_id={sha}", "-f", f"path={x['path']}",
                        "-F", f"line={x['line']}", "-f", "side=RIGHT"]
                if "start_line" in x:
                    args += ["-F", f"start_line={x['start_line']}", "-f", "start_side=RIGHT"]
                r2 = subprocess.run(args, capture_output=True, text=True)
                if r2.returncode:
                    sys.exit(f"Posted {len(posted)} of {len(marked)}; {c['path']}:{c['line']} failed: "
                             + ((r2.stderr or r2.stdout).strip() or f"exit {r2.returncode}"))
                posted.append((c, json.loads(r2.stdout or "{}").get("html_url") or m["url"]))
            review_url = posted[0][1] if posted else m["url"]
        else:
            sys.exit("Couldn't post the review: " + ((res.stderr or res.stdout).strip() or f"exit {res.returncode}"))
    now_ = time.strftime("%Y-%m-%d %H:%M")
    for c, url in posted:
        key = f"{c['path']}:{c['line']}"
        write_thread_meta(d, key, status="posted", url=url, posted=now_)
        append_thread(d, key, "you", f"Posted to the PR: {url}\n\n> {post_body(c)}")
    print(json.dumps({"url": review_url, "posted": len(posted)}))


def cmd_comment_status(d, key, status):
    if status not in ("open", "post", "dropped"):
        sys.exit("Status is open, post or dropped.")
    if read_thread(d, key)["status"] == "posted":
        sys.exit("It's already posted to the PR.")
    write_thread_meta(d, key, status=status)
    print(json.dumps({"status": status}))


def main(argv):
    cmd, rest = (argv[0] if argv else ""), argv[1:]
    if cmd == "path" and rest:
        info = parse_url(rest[0])
        d = review_dir_for(info)
        os.makedirs(d, exist_ok=True)
        print(os.path.join(d, "review.md"))
    elif cmd == "find-local" and rest:
        p = find_local(rest[0])
        if not p:
            sys.exit(f"No local clone of {rest[0]} in {', '.join(CODE_DIRS)}.")
        print(p)
    elif cmd == "check" and rest:
        problems = check(os.path.expanduser(rest[0]))
        if problems:
            print("\n".join("✗ " + p for p in problems))
            sys.exit(1)
        print("✓ no problems")
    elif cmd == "list":
        cmd_list()
    elif cmd == "data" and rest:
        cmd_data(review_dir_arg(rest[0]))
    elif cmd == "status" and rest:
        cmd_status(review_dir_arg(rest[0]))
    elif cmd == "checkout" and rest:
        cmd_checkout(review_dir_arg(rest[0]))
    elif cmd == "ask" and rest:
        shown = rest[rest.index("--shown") + 1] if "--shown" in rest[:-1] else None
        comment = rest[rest.index("--comment") + 1] if "--comment" in rest[:-1] else None
        cmd_ask(review_dir_arg(rest[0]), sys.stdin.read(), shown, comment)
    elif cmd == "post" and rest:
        cmd_post(review_dir_arg(rest[0]), "" if sys.stdin.isatty() else sys.stdin.read())
    elif cmd == "comment-status" and len(rest) > 2:
        cmd_comment_status(review_dir_arg(rest[0]), rest[1], rest[2])
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
