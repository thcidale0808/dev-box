#!/usr/bin/env python3
"""Search the key learnings and retros the ticket board saved, for Claude Code, Codex and the board.

Full-text search (SQLite FTS5, BM25 ranking) over ~/notes/tickets/<plan>/<ID>.learnings.md and
retro-*.md. Each bullet or paragraph is indexed on its own, so a search returns a few short excerpts,
not whole files. The index is a cache: it's brought up to date before every search.

  notes_search.py search "<query>" [--plan P] [--limit N]   print the best matches
  notes_search.py reindex                                   rebuild the index from scratch
  notes_search.py serve                                     run as an MCP server on stdio (tool: search_learnings)

Paths: TICKET_NOTES_DIR (default ~/notes/tickets), NOTES_SEARCH_DB (default ~/.cache/notes-search/index.db).
"""
import glob
import json
import os
import re
import sqlite3
import sys

NOTES_DIR = os.path.expanduser(os.environ.get("TICKET_NOTES_DIR", "~/notes/tickets"))
DB_PATH = os.path.expanduser(os.environ.get("NOTES_SEARCH_DB", "~/.cache/notes-search/index.db"))
SCHEMA_VERSION = 1
MAX_LIMIT = 8
EXCERPT = 500      # characters per match
BUDGET = 3200      # characters per search, about 800 tokens
STOP = set("""a an and are as at be but by can could did do does for from had has have how i if in into is it its
of on or our should so than that the their then there these they this to was we were what when where which who
why will with would you your about after before not no any all only also just more most other some such""".split())


def sources():
    pats = ("*/*.learnings.md", "*/retro-*.md")
    return sorted({p for pat in pats for p in glob.glob(os.path.join(NOTES_DIR, pat))})


def connect():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    db = sqlite3.connect(DB_PATH)
    if db.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
        db.executescript("""
            DROP TABLE IF EXISTS files; DROP TABLE IF EXISTS chunks;
            CREATE TABLE files (path TEXT PRIMARY KEY, mtime REAL, size INTEGER);
            CREATE VIRTUAL TABLE chunks USING fts5(
                text, section, title, path UNINDEXED, plan UNINDEXED, ticket UNINDEXED, kind UNINDEXED,
                tokenize = "porter unicode61 remove_diacritics 2");
        """)
        db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        db.commit()
    return db


def chunks(text):
    """(section, chunk) pairs: each top-level bullet with its continuation lines, or each paragraph."""
    section, cur, out = "", [], []

    def flush():
        body = "\n".join(cur).strip()
        if body:
            out.append((section, body))
        cur.clear()

    for line in text.splitlines():
        if re.match(r"#{1,6} ", line):
            flush()
            section = line.lstrip("#").strip() if not line.startswith("# ") else section
        elif re.match(r"(\d+\.|[-*]) ", line):  # a new top-level item
            flush()
            cur.append(line)
        elif not line.strip():
            if cur and not re.match(r"(\d+\.|[-*]) ", cur[0]):
                flush()  # a blank line ends a paragraph, but not a list item's sub-points
        else:
            cur.append(line)
    flush()
    return out


def index_file(db, path):
    name = os.path.basename(path)
    plan = os.path.basename(os.path.dirname(path))
    kind = "retro" if name.startswith("retro-") else "learnings"
    ticket = name.split(".")[0] if kind == "learnings" else ""
    with open(path, encoding="utf-8", errors="replace") as f:
        text = f.read()
    m = re.search(r"^# (.+)$", text, re.M)
    title = m.group(1).strip() if m else name
    for section, body in chunks(text):
        if body.startswith(">") or body.startswith("_"):  # the board's header lines
            continue
        db.execute("INSERT INTO chunks (text, section, title, path, plan, ticket, kind) VALUES (?,?,?,?,?,?,?)",
                   (body, section, title, path, plan, ticket, kind))


def sync(db):
    """Bring the index up to date with the files: cheap when nothing changed."""
    known = {p: (m, s) for p, m, s in db.execute("SELECT path, mtime, size FROM files")}
    now = {}
    for p in sources():
        st = os.stat(p)
        now[p] = (st.st_mtime, st.st_size)
    changed = [p for p in now if known.get(p) != now[p]]
    gone = [p for p in known if p not in now]
    for p in changed + gone:
        db.execute("DELETE FROM chunks WHERE path = ?", (p,))
        db.execute("DELETE FROM files WHERE path = ?", (p,))
    for p in changed:
        index_file(db, p)
        db.execute("INSERT INTO files VALUES (?,?,?)", (p, *now[p]))
    if changed or gone:
        db.commit()


def fts_query(query):
    words = [w for w in re.findall(r"\w+", query.lower()) if w not in STOP and len(w) > 1]
    words = list(dict.fromkeys(words))[:24]
    return " OR ".join('"' + w.replace('"', "") + '"' for w in words)


def search(query, plan=None, limit=5):
    """The best matches, most relevant first: [{text, plan, ticket, kind, section, path}]."""
    q = fts_query(query)
    if not q:
        return []
    limit = max(1, min(int(limit or 5), MAX_LIMIT))
    db = connect()
    try:
        sync(db)
        sql = ("SELECT text, plan, ticket, kind, section, path FROM chunks WHERE chunks MATCH ?"
               + (" AND plan = ?" if plan else "") + " ORDER BY bm25(chunks, 1.0, 0.6, 0.4) LIMIT ?")
        rows = db.execute(sql, (q, plan, limit) if plan else (q, limit)).fetchall()
    finally:
        db.close()
    out, used = [], 0
    for text, pl, ticket, kind, section, path in rows:
        text = text if len(text) <= EXCERPT else text[:EXCERPT].rsplit(" ", 1)[0] + " …"
        if used + len(text) > BUDGET:
            break
        used += len(text)
        out.append({"text": text, "plan": pl, "ticket": ticket, "kind": kind, "section": section,
                    "path": path.replace(os.path.expanduser("~"), "~", 1)})
    return out


def render(results):
    if not results:
        return "No past learnings match."
    lines = []
    for r in results:
        where = f"{r['plan']} {r['ticket'] or 'retro'}" + (f" · {r['section']}" if r["section"] else "")
        lines.append(f"[{where}] ({r['path']})\n{r['text']}")
    return "\n\n".join(lines)


# ---- MCP server (JSON-RPC 2.0, one message per line on stdin/stdout) ----

TOOL = {
    "name": "search_learnings",
    "description": ("Search the key learnings and retros from past tickets, across every plan. Returns a few "
                    "short excerpts with their source. Use once before a decision that past work may inform; "
                    "search with specific terms (module, function, error, tool names)."),
    "inputSchema": {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "Specific terms: names of modules, functions, errors, tools"},
            "plan": {"type": "string", "description": "Only this plan (its file name without .md)"},
            "limit": {"type": "integer", "description": f"Matches to return, 1–{MAX_LIMIT} (default 5)"},
        },
        "required": ["query"],
    },
    "annotations": {"title": "Search past learnings", "readOnlyHint": True, "openWorldHint": False},
}


def handle(msg):
    method, mid = msg.get("method"), msg.get("id")
    if mid is None:
        return None  # a notification
    if method == "initialize":
        version = (msg.get("params") or {}).get("protocolVersion") or "2025-06-18"
        result = {"protocolVersion": version, "capabilities": {"tools": {}},
                  "serverInfo": {"name": "notes-search", "version": "1.0"}}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": [TOOL]}
    elif method == "tools/call":
        p = msg.get("params") or {}
        args = p.get("arguments") or {}
        if p.get("name") != TOOL["name"]:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": f"Unknown tool {p.get('name')}"}}
        try:
            text = render(search(str(args.get("query", "")), args.get("plan") or None, args.get("limit") or 5))
            result = {"content": [{"type": "text", "text": text}], "isError": False}
        except Exception as e:  # report it to the agent, keep serving
            result = {"content": [{"type": "text", "text": f"Search failed: {e}"}], "isError": True}
    else:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"Method not found: {method}"}}
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def serve():
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
        else:
            reply = handle(msg) if isinstance(msg, dict) else None
        if reply is not None:
            sys.stdout.write(json.dumps(reply) + "\n")
            sys.stdout.flush()


def main(argv):
    if argv[:1] == ["serve"]:
        serve()
    elif argv[:1] == ["reindex"]:
        if os.path.exists(DB_PATH):
            os.remove(DB_PATH)
        db = connect()
        sync(db)
        n = db.execute("SELECT count(*) FROM chunks").fetchone()[0]
        print(f"Indexed {n} excerpts from {len(sources())} files.")
    elif argv[:1] == ["search"] and len(argv) > 1:
        rest, plan, limit, words = argv[1:], None, 5, []
        while rest:
            a = rest.pop(0)
            if a == "--plan" and rest:
                plan = rest.pop(0)
            elif a == "--limit" and rest:
                limit = int(rest.pop(0))
            else:
                words.append(a)
        print(render(search(" ".join(words), plan, limit)))
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
