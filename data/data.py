#!/usr/bin/env python3
"""Backend of the data board (Neovim, Space fd): investigate a question in ClickHouse with an analyst agent.

Each investigation lives in its own folder, $DATA_DIR/<slug>/ (default ~/notes/data):
  investigation.md   the question, the current answer, findings (each citing its queries: [Q3]), hypotheses
                     with their status, open questions and caveats (format: see FORMAT below)
  queries/Q003-<name>.sql   every query run, with its purpose; Q003-<name>.json the result (for charts),
                     Q003-<name>.md the result as a table; Q003-<name>.chart.json an optional Vega-Lite spec
  chat.md            the conversation with the analyst
  .session.json      the analyst's Claude Code session (internal)
What's learned about a database (what tables mean, gotchas) is kept across investigations in
$DATA_DIR/_knowledge/<connection>-<database>.md; the analyst reads it first and adds to it.

ClickHouse is reached over HTTP. Connections come from $DATA_CONNECTIONS (default
~/.config/data-board/connections.toml, private to you; `add-connection` writes it):
  [local]
  url = "http://localhost:8123"
  user = "analyst"
  password = "..."
  database = "app"
or from the environment: CLICKHOUSE_URL, CLICKHOUSE_USER, CLICKHOUSE_PASSWORD, CLICKHOUSE_DATABASE for
"default", CLICKHOUSE_NAME_URL and so on for a connection named NAME.
Every query is read-only (readonly=1) with limits on time, result rows and bytes read, and a query that
would read more than DATA_MAX_READ_ROWS rows (EXPLAIN ESTIMATE) needs --force, which only the user gives.

  data.py connections                          the configured connections (JSON)
  data.py add-connection <name> --url U --user N [--database D]   save one (password on stdin), test it
  data.py new "<title>" --question Q [--connection C] [--database D] [--json]   a new investigation
  data.py list                                 every investigation (JSON), most recent first
  data.py data <dir>                           one investigation, parsed (JSON)
  data.py schema <dir> [--refresh] [--json]    the database's tables and columns (markdown, or JSON; cached in _knowledge/)
  data.py query <dir> --purpose P [--name N] [--by you] [--force]   run a read-only query (SQL on stdin), save it (JSON)
  data.py run <dir> <Q3> [--force]             run a saved query again (after editing its .sql) (JSON)
  data.py edit <dir> <Q3> [--force]            replace the query's SQL (on stdin) and run it in place (JSON)
  data.py chart <dir> <Q3>                     write the query's chart page (HTML) and print its path
  data.py ask <dir> [--shown T]                one turn with the analyst (Claude Code); message on stdin (JSON)
  data.py notebook <dir>                       export the investigation as a Jupyter notebook; print its path
"""
import base64
import glob
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.realpath(__file__))
DATA_DIR = os.path.expanduser(os.environ.get("DATA_DIR") or "~/notes/data")
KNOWLEDGE = os.path.join(DATA_DIR, "_knowledge")
CLAUDE = os.environ.get("DATA_AGENT") or "claude"
MAX_READ_ROWS = int(os.environ.get("DATA_MAX_READ_ROWS") or 2_000_000_000)
LIMITS = {"readonly": "1", "max_execution_time": os.environ.get("DATA_MAX_SECONDS") or "120",
          "max_result_rows": "10000", "result_overflow_mode": "break",
          "max_bytes_to_read": os.environ.get("DATA_MAX_BYTES") or str(200 * 1024 ** 3)}
SECTIONS = ["Question", "Answer", "Findings", "Hypotheses", "Open questions", "Caveats"]
HYP_RE = re.compile(r"^- \[(testing|supported|refuted|open)\]\s*(.+)$", re.I)
REF_RE = re.compile(r"\[(Q\d+)(?:\s*,\s*(Q\d+))*\]")
QID_RE = re.compile(r"\bQ(\d+)\b")
MSG_RE = re.compile(r"^<!-- msg: (you|analyst) · ([^>]*?) -->$", re.M)
WRITE_RE = re.compile(r"^\s*(insert|alter|create|drop|truncate|rename|optimize|delete|update|grant|revoke|system|"
                      r"kill|attach|detach|exchange|undrop|backup|restore|set)\b", re.I)

FORMAT = """---
title: Churn by plan since October
question: Why did churn go up in October?
connection: default
database: app
status: exploring
created: 2026-12-06 14:00
updated: 2026-12-06 14:20
---

# Churn by plan since October

## Question

Why did churn go up in October? (the user's words, and what "churn" means here)

## Answer

One to three lines: the current best answer and how sure you are. "Not yet." until there is one.

## Findings

- 30-day churn rose from 9% to 14% in October, all of it in India [Q4, Q6]
- Free plans churn 3x more than pro [Q3]

## Hypotheses

- [supported] The rise comes from one country — India alone explains it [Q6]
- [refuted] A pricing change — plan mix didn't move [Q5]
- [testing] India users hit errors after the October release

## Open questions

- Is there an incident or release on the India side in early October?

## Caveats

- `users.churned_at` is NULL for active users; churn = churned within 30 days of signup [Q2]
"""


def now():
    return time.strftime("%Y-%m-%d %H:%M")


def home(p):
    return p.replace(os.path.expanduser("~"), "~", 1) if p else p


# ---- connections ----

CONN_FILE = os.path.expanduser(os.environ.get("DATA_CONNECTIONS") or "~/.config/data-board/connections.toml")


def file_connections():
    if not os.path.isfile(CONN_FILE):
        return {}
    import tomllib
    with open(CONN_FILE, "rb") as f:
        return {k: v for k, v in tomllib.load(f).items() if isinstance(v, dict) and v.get("url")}


def connection(name):
    fc = file_connections()
    if not name:
        name = "default" if (os.environ.get("CLICKHOUSE_URL") or "default" in fc) else (next(iter(fc), None) or "default")
    if name in fc:
        c = fc[name]
        return {"name": name, "url": c["url"].rstrip("/"), "user": c.get("user") or "default",
                "password": c.get("password") or "", "database": c.get("database") or ""}
    pre = "CLICKHOUSE_" if name == "default" else f"CLICKHOUSE_{name.upper()}_"
    url = os.environ.get(pre + "URL")
    if not url:
        sys.exit(f"No ClickHouse connection \"{name}\": add one on the data board (Space fd), or in {home(CONN_FILE)}, "
                 f"or set {pre}URL, {pre}USER and {pre}PASSWORD.")
    return {"name": name, "url": url.rstrip("/"), "user": os.environ.get(pre + "USER") or "default",
            "password": os.environ.get(pre + "PASSWORD") or "", "database": os.environ.get(pre + "DATABASE") or ""}


def connections():
    out = list(file_connections())
    for k in sorted(os.environ):
        m = re.fullmatch(r"CLICKHOUSE_(?:([A-Z0-9_]+)_)?URL", k)
        if m and (m.group(1) or "default").lower() not in out:
            out.append((m.group(1) or "default").lower())
    return out


def toml_str(v):
    return json.dumps(str(v))  # a JSON string is a valid TOML basic string


def cmd_add_connection(name, url, user, database, password):
    name = re.sub(r"[^a-z0-9_-]+", "-", name.lower()).strip("-")
    if not name or not url:
        sys.exit("A connection needs a name and a URL (e.g. https://host:8443 or http://localhost:8123).")
    conn = {"name": name, "url": url.rstrip("/"), "user": user or "default", "password": password, "database": database or ""}
    ok, res = ch(conn, "SELECT version(), currentUser(), currentDatabase()")
    if not ok:
        sys.exit(f"Couldn't connect: {res}")
    fc = file_connections()
    fc[name] = {k: conn[k] for k in ("url", "user", "password", "database") if conn[k]}
    os.makedirs(os.path.dirname(CONN_FILE), exist_ok=True)
    text = "# ClickHouse connections for the data board (Space fd). Private: it holds passwords.\n\n" + "\n".join(
        f"[{n}]\n" + "".join(f"{k} = {toml_str(v)}\n" for k, v in c.items()) for n, c in fc.items())
    fd = os.open(CONN_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.chmod(CONN_FILE, 0o600)
    v, u, db = res["data"][0]
    print(json.dumps({"name": name, "version": v, "user": u, "database": database or db, "file": CONN_FILE}))


def ch(conn, sql, database=None, settings=None, fmt="JSONCompact", timeout=180, limits=True):
    """Run SQL over HTTP. Returns (ok, parsed JSON or error text). The limits go as settings; a user whose
    profile is readonly=1 can't change settings at all, so then it runs under the server profile's own limits."""
    params = dict(LIMITS) if limits else {}
    params.update(settings or {})
    if database:
        params["database"] = database
    if limits:
        params["default_format"] = fmt
    query = sql if limits else f"{sql}\nFORMAT {fmt}"
    req = urllib.request.Request(conn["url"] + "/?" + urllib.parse.urlencode(params), data=query.encode(), method="POST")
    token = base64.b64encode(f"{conn['user']}:{conn['password']}".encode()).decode()
    req.add_header("Authorization", f"Basic {token}")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as res:
            body = res.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        err = " ".join(e.read().decode("utf-8", "replace").split())[:1500]
        if limits and "Cannot modify" in err and "readonly" in err.lower():
            return ch(conn, sql, database, None, fmt, timeout, limits=False)
        return False, err
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        return False, f"can't reach {conn['url']}: {e}"
    if fmt.startswith("JSON"):
        try:
            return True, json.loads(body)
        except ValueError:
            return False, body[:1500]
    return True, body


# ---- investigation.md ----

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
    with open(path, encoding="utf-8") as f:
        text = f.read()
    m = re.match(r"---\n(.*?)\n---\n?", text, re.S)
    lines, rest = (m.group(1).splitlines(), text[m.end():]) if m else ([], text)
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
    out = []
    for line in (text or "").splitlines():
        if line.startswith("- "):
            out.append(line[2:].strip())
        elif out and line.startswith(("  ", "\t")) and line.strip():
            out[-1] += " " + line.strip()
    return out


def refs(text):
    return sorted({f"Q{int(n)}" for n in QID_RE.findall(" ".join(re.findall(r"\[[^\]]*Q\d+[^\]]*\]", text)))},
                  key=lambda q: int(q[1:]))


def parse(path):
    with open(path, encoding="utf-8") as f:
        text = f.read()
    meta, body = front_matter(text)
    secs = sections(body)
    title = re.search(r"^# (.+)$", body, re.M)
    hyps = []
    for b in bullets(secs.get("Hypotheses")):
        m = HYP_RE.match("- " + b)
        hyps.append({"status": m.group(1).lower() if m else "open", "text": (m.group(2) if m else b), "refs": refs(b)})
    return {"meta": meta, "title": meta.get("title") or (title.group(1).strip() if title else "Investigation"),
            "sections": secs, "findings": [{"text": b, "refs": refs(b)} for b in bullets(secs.get("Findings"))
                                           if not re.match(r"^(none|not yet)\.?$", b, re.I)],
            "hypotheses": hyps}


def check(path):
    r = parse(path)
    problems = []
    for k in ("title", "question", "status"):
        if not r["meta"].get(k):
            problems.append(f"front matter: `{k}` is missing")
    for s in SECTIONS:
        if s not in r["sections"]:
            problems.append(f"section `## {s}` is missing (write `Not yet.` or `None.`)")
    extra = [s for s in r["sections"] if s not in SECTIONS]
    if extra:
        problems.append("unknown sections: " + ", ".join(extra))
    known = {q["id"] for q in list_queries(os.path.dirname(path))}
    for f in r["findings"]:
        if not f["refs"]:
            problems.append(f"Findings: cite the queries behind it, e.g. [Q3]: {f['text'][:70]}")
        for q in f["refs"]:
            if q not in known:
                problems.append(f"Findings: {q} doesn't exist (queries/ has {', '.join(sorted(known)) or 'none'})")
    for h in r["hypotheses"]:
        if h["status"] == "open" and not HYP_RE.match("- [open] " + h["text"]):
            pass
    return problems


def inv_dir(arg):
    d = os.path.expanduser(arg)
    if os.path.isfile(d):
        d = os.path.dirname(d)
    if not os.path.isfile(os.path.join(d, "investigation.md")):
        sys.exit(f"No investigation.md in {d}.")
    return d


def knowledge_path(meta):
    name = re.sub(r"[^a-z0-9_-]+", "-", f"{meta.get('connection') or 'default'}-{meta.get('database') or 'default'}".lower())
    return os.path.join(KNOWLEDGE, name + ".md")


# ---- queries ----

def list_queries(d):
    out = []
    for p in sorted(glob.glob(os.path.join(d, "queries", "Q*.sql"))):
        m = re.match(r"Q(\d+)-?(.*)\.sql$", os.path.basename(p))
        if not m:
            continue
        base = p[:-4]
        with open(p, encoding="utf-8") as f:
            text = f.read()
        purpose = (re.search(r"^-- purpose: (.*)$", text, re.M) or [None, ""])[1]
        by = (re.search(r"^-- by: (\w+)$", text, re.M) or [None, "analyst"])[1]
        meta = {}
        if os.path.isfile(base + ".json"):
            try:
                with open(base + ".json", encoding="utf-8") as f:
                    meta = json.load(f).get("stats", {})
            except (OSError, ValueError):
                meta = {}
        out.append({"id": f"Q{int(m.group(1))}", "n": int(m.group(1)), "name": m.group(2), "path": p, "by": by,
                    "purpose": purpose, "sql": re.sub(r"^-- .*\n", "", text, flags=re.M).strip(), "stats": meta,
                    "result": base + ".json" if os.path.isfile(base + ".json") else None,
                    "chart": base + ".chart.json" if os.path.isfile(base + ".chart.json") else None,
                    "edited": os.path.isfile(base + ".json") and os.path.getmtime(p) > os.path.getmtime(base + ".json") + 1})
    return sorted(out, key=lambda q: q["n"])


def find_query(d, qid):
    n = int(re.sub(r"\D", "", qid) or 0)
    q = next((q for q in list_queries(d) if q["n"] == n), None)
    if not q:
        sys.exit(f"No query {qid} in {d}/queries.")
    return q


def md_table(columns, rows, limit=60):
    def cell(v):
        s = "∅" if v is None else (json.dumps(v) if isinstance(v, (list, dict)) else str(v))
        return s.replace("|", "\\|").replace("\n", " ")[:80]
    out = ["| " + " | ".join(c["name"] for c in columns) + " |", "|" + "---|" * len(columns)]
    out += ["| " + " | ".join(cell(v) for v in r) + " |" for r in rows[:limit]]
    if len(rows) > limit:
        out.append(f"\n… {len(rows) - limit} more rows in the .json")
    return "\n".join(out)


def guard(sql):
    body = re.sub(r"--[^\n]*|/\*.*?\*/", " ", sql, flags=re.S).strip().rstrip(";").strip()
    if not body:
        sys.exit("No SQL.")
    if ";" in body:
        sys.exit("One statement per query.")
    if WRITE_RE.match(body) or not re.match(r"^\s*(select|with|show|describe|desc|explain|exists|\()", body, re.I):
        sys.exit("Only read-only queries: SELECT, WITH, SHOW, DESCRIBE, EXPLAIN.")
    if re.search(r"\bSETTINGS\b[^)]*\breadonly\s*=", body, re.I):
        sys.exit("Don't change readonly in the query.")
    return re.sub(r"\s+FORMAT\s+\w+\s*$", "", body, flags=re.I)  # results always come back as JSON


def estimate(conn, db, body):
    """Rows the query would read, from EXPLAIN ESTIMATE (None when it can't tell)."""
    if not re.match(r"^\s*(select|with|\()", body, re.I):
        return None
    ok, res = ch(conn, "EXPLAIN ESTIMATE " + body, db)
    if not ok or not isinstance(res, dict):
        return None
    names = [c["name"] for c in res.get("meta", [])]
    if "rows" not in names:
        return None
    i = names.index("rows")
    return sum(int(r[i]) for r in res.get("data", []))


def execute(d, sql, purpose, name, force, path=None, by=None):
    r = parse(os.path.join(d, "investigation.md"))
    conn = connection(r["meta"].get("connection"))
    db = r["meta"].get("database") or conn["database"] or None
    body = guard(sql)
    rows_est = estimate(conn, db, body)
    pending = rows_est is not None and rows_est > MAX_READ_ROWS and not force
    if not pending:
        started = time.time()
        ok, res = ch(conn, body, db)
        elapsed = round(time.time() - started, 2)
    if path is None:
        qs = list_queries(d)
        n = (qs[-1]["n"] + 1) if qs else 1
        slug = re.sub(r"[^a-z0-9]+", "-", (name or purpose or "query").lower()).strip("-")[:40] or "query"
        os.makedirs(os.path.join(d, "queries"), exist_ok=True)
        path = os.path.join(d, "queries", f"Q{n:03d}-{slug}.sql")
    qid = "Q" + str(int(re.match(r"Q(\d+)", os.path.basename(path)).group(1)))
    if by is None and os.path.isfile(path):  # a rerun keeps who wrote it
        by = (re.search(r"^-- by: (\w+)$", open(path, encoding="utf-8").read(), re.M) or [None, None])[1]
    with open(path, "w", encoding="utf-8") as f:
        f.write(f"-- purpose: {purpose}\n" + (f"-- by: {by}\n" if by else "")
                + f"-- ran: {now()} on {conn['name']}{'/' + db if db else ''}\n{body}\n")
    base = path[:-4]
    if pending:  # saved, not run: the user approves it on the board (R)
        with open(base + ".json", "w", encoding="utf-8") as f:
            json.dump({"id": qid, "purpose": purpose, "columns": [], "data": [],
                       "stats": {"pending": True, "estimated_rows": rows_est, "ran": None}}, f)
        with open(base + ".md", "w", encoding="utf-8") as f:
            f.write(f"# {qid} — {purpose}\n\nNot run: it would read about {rows_est:,} rows "
                    f"(limit {MAX_READ_ROWS:,}). Waiting for the user's approval (R on the board).\n")
        print(json.dumps({"id": qid, "path": path, "needs_approval": True, "estimated_rows": rows_est,
                          "message": f"Not run: {qid} would read about {rows_est:,} rows (limit {MAX_READ_ROWS:,}). "
                                     f"Narrow it (time range, SAMPLE, the sort key), or ask the user to approve "
                                     f"{qid} with R on the board."}))
        return
    if not ok:
        with open(base + ".md", "w", encoding="utf-8") as f:
            f.write(f"# {qid} — {purpose}\n\nFailed: {res}\n")
        if os.path.exists(base + ".json"):
            os.remove(base + ".json")
        print(json.dumps({"id": qid, "path": path, "error": res}))
        return
    stats = res.get("statistics") or {}
    cols, data = res.get("meta", []), res.get("data", [])
    truncated = int(res.get("rows_before_limit_at_least") or len(data)) > len(data) or len(data) >= int(LIMITS["max_result_rows"])
    info = {"elapsed": stats.get("elapsed", elapsed), "rows_read": stats.get("rows_read"),
            "bytes_read": stats.get("bytes_read"), "rows": len(data), "truncated": truncated,
            "estimated_rows": rows_est, "ran": now()}
    with open(base + ".json", "w", encoding="utf-8") as f:
        json.dump({"id": qid, "purpose": purpose, "columns": cols, "data": data, "stats": info}, f)
    with open(base + ".md", "w", encoding="utf-8") as f:
        f.write(f"# {qid} — {purpose}\n\n```sql\n{body}\n```\n\n{md_table(cols, data)}\n\n"
                f"_{len(data)} rows{' (truncated)' if truncated else ''} · {info['elapsed']}s · "
                f"read {info['rows_read'] or '?'} rows_\n")
    preview = data[:25]
    print(json.dumps({"id": qid, "path": path, "columns": cols, "rows": preview, "total_rows": len(data),
                      "truncated": truncated, "stats": info}, default=str))


# ---- schema ----

def lit(v):
    return "'" + str(v).replace("\\", "\\\\").replace("'", "\\'") + "'"


def cmd_schema(d, refresh, as_json=False):
    r = parse(os.path.join(d, "investigation.md"))
    conn = connection(r["meta"].get("connection"))
    db = r["meta"].get("database") or conn["database"] or "default"
    path = knowledge_path(r["meta"])[:-3] + ".schema.md"
    jpath = path[:-3] + ".json"
    fresh = os.path.isfile(path) and os.path.isfile(jpath) and time.time() - os.path.getmtime(path) < 86400
    if fresh and not refresh:
        print(open(jpath if as_json else path, encoding="utf-8").read())
        return
    ok, tables = ch(conn, f"SELECT name, engine, total_rows, total_bytes, sorting_key, partition_key, comment "
                          f"FROM system.tables WHERE database = {lit(db)} AND NOT is_temporary ORDER BY name", db)
    if not ok:
        sys.exit(f"Couldn't read the schema: {tables}")
    ok, cols = ch(conn, f"SELECT table, name, type, comment FROM system.columns WHERE database = {lit(db)} "
                        f"ORDER BY table, position", db)
    if not ok:
        sys.exit(f"Couldn't read the columns: {cols}")
    by = {}
    for t, n, ty, cm in cols["data"]:
        by.setdefault(t, []).append((n, ty, cm))
    out = [f"# Schema: {conn['name']}/{db}", "", f"_Read {now()} from system.tables and system.columns._", ""]
    for name, engine, rows, size, sk, pk, comment in tables["data"]:
        mb = f"{int(size) / 1024 ** 2:,.1f} MB" if size not in (None, "") else "?"
        out.append(f"## {name}")
        out.append(f"{engine} · {int(rows):,} rows · {mb}" + (f" · ORDER BY {sk}" if sk else "")
                   + (f" · PARTITION BY {pk}" if pk else "") if rows not in (None, "") else engine)
        if comment:
            out.append(comment)
        out += [f"- `{n}` {ty}" + (f" — {cm}" if cm else "") for n, ty, cm in by.get(name, [])]
        out.append("")
    tables_json = [{"name": name, "engine": engine, "rows": int(rows) if rows not in (None, "") else None,
                    "bytes": int(size) if size not in (None, "") else None, "sorting_key": sk, "comment": comment,
                    "columns": [{"name": n, "type": ty, "comment": cm} for n, ty, cm in by.get(name, [])]}
                   for name, engine, rows, size, sk, pk, comment in tables["data"]]
    os.makedirs(KNOWLEDGE, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(out))
    with open(jpath, "w", encoding="utf-8") as f:
        json.dump({"database": db, "tables": tables_json}, f)
    print(json.dumps({"database": db, "tables": tables_json}) if as_json else "\n".join(out))


# ---- charts ----

def default_spec(res):
    cols = res["columns"]
    num = [c["name"] for c in cols if re.match(r"(Nullable\()?(U?Int|Float|Decimal)", c["type"])]
    time_ = [c["name"] for c in cols if re.match(r"(Nullable\()?Date", c["type"])]
    cat = [c["name"] for c in cols if c["name"] not in num and c["name"] not in time_]
    if not num:
        return None
    y = num[0] if (time_ or cat) else num[-1]
    if time_:
        enc = {"x": {"field": time_[0], "type": "temporal"}, "y": {"field": y, "type": "quantitative"}}
        if cat:
            enc["color"] = {"field": cat[0], "type": "nominal"}
        return {"mark": {"type": "line", "point": True}, "encoding": enc}
    if cat:
        return {"mark": "bar", "encoding": {"y": {"field": cat[0], "type": "nominal", "sort": "-x"},
                                             "x": {"field": y, "type": "quantitative"}}}
    return {"mark": "bar", "encoding": {"x": {"field": num[0], "bin": True}, "y": {"aggregate": "count"}}}


def cmd_chart(d, qid):
    q = find_query(d, qid)
    if not q["result"]:
        sys.exit(f"{q['id']} has no result: run it first.")
    with open(q["result"], encoding="utf-8") as f:
        res = json.load(f)
    spec = None
    if q["chart"]:
        with open(q["chart"], encoding="utf-8") as f:
            spec = json.load(f)
    spec = spec or default_spec(res)
    if not spec:
        sys.exit(f"{q['id']} has no numeric column to chart.")
    names = [c["name"] for c in res["columns"]]
    values = [dict(zip(names, row)) for row in res["data"]]
    spec = dict(spec)
    spec.setdefault("$schema", "https://vega.github.io/schema/vega-lite/v5.json")
    spec.setdefault("title", f"{q['id']} — {q['purpose']}")
    spec.setdefault("width", "container")
    spec.setdefault("height", 420)
    spec["data"] = {"values": values}
    page = q["path"][:-4] + ".html"
    sql = q["sql"].replace("<", "&lt;")
    with open(page, "w", encoding="utf-8") as f:
        f.write(f"""<!doctype html><html><head><meta charset="utf-8"><title>{q['id']} — {q['purpose']}</title>
<script src="https://cdn.jsdelivr.net/npm/vega@5"></script><script src="https://cdn.jsdelivr.net/npm/vega-lite@5"></script>
<script src="https://cdn.jsdelivr.net/npm/vega-embed@6"></script>
<style>body{{font:14px -apple-system,sans-serif;margin:24px;background:#1a1b26;color:#c0caf5}}#chart{{width:100%}}
pre{{background:#24283b;padding:12px;border-radius:6px;overflow:auto;color:#a9b1d6}}</style></head><body>
<div id="chart"></div><pre>{sql}</pre>
<script>vegaEmbed('#chart', {json.dumps(spec, default=str)}, {{theme: 'dark', actions: true}});</script></body></html>""")
    print(page)


# ---- notebook export ----

def cmd_notebook(d):
    r = parse(os.path.join(d, "investigation.md"))
    m = r["meta"]
    conn = connection(m.get("connection"))
    cells = []

    def md(text):
        cells.append({"cell_type": "markdown", "metadata": {}, "source": text})

    def code(text):
        cells.append({"cell_type": "code", "execution_count": None, "metadata": {}, "outputs": [], "source": text})

    md(f"# {r['title']}\n\n**Question:** {m.get('question', '')}\n\n**Answer:** {r['sections'].get('Answer', '')}")
    code(f"import tomllib, pathlib\nimport clickhouse_connect\n\n"
         f"# the data board's connection \"{conn['name']}\" ({home(CONN_FILE)}), read-only\n"
         f"conn = tomllib.loads(pathlib.Path({json.dumps(home(CONN_FILE))}).expanduser().read_text())"
         f".get({json.dumps(conn['name'])}, {{}})\n"
         f"client = clickhouse_connect.get_client(dsn=conn.get('url', {json.dumps(conn['url'])}), "
         f"username=conn.get('user', {json.dumps(conn['user'])}),\n"
         f"    password=conn.get('password', ''), database={json.dumps(m.get('database') or conn['database'] or 'default')})")
    for q in list_queries(d):
        md(f"## {q['id']} — {q['purpose']}")
        code(f"{q['id'].lower()} = client.query_df('''\n{q['sql']}\n''')\n{q['id'].lower()}")
    if r["findings"]:
        md("## Findings\n\n" + "\n".join(f"- {f['text']}" for f in r["findings"]))
    nb = {"cells": cells, "metadata": {"kernelspec": {"name": "python3-nvim", "display_name": "Python 3 (nvim)",
                                                      "language": "python"}, "language_info": {"name": "python"}},
          "nbformat": 4, "nbformat_minor": 5}
    path = os.path.join(d, os.path.basename(d.rstrip("/")) + ".ipynb")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(nb, f, indent=1)
    print(path)


# ---- chat and the analyst ----

def read_chat(d):
    path = os.path.join(d, "chat.md")
    if not os.path.isfile(path):
        return []
    text = open(path, encoding="utf-8").read()
    marks = list(MSG_RE.finditer(text))
    out = []
    for i, mk in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        body = re.sub(r"^\*\*(you|analyst)\*\* · [^\n]*\n\n?", "", text[mk.end():end].strip("\n"))
        out.append({"who": mk.group(1), "when": mk.group(2), "text": body.strip()})
    return out


def append_chat(d, who, text, title=""):
    path = os.path.join(d, "chat.md")
    new = not os.path.isfile(path)
    with open(path, "a", encoding="utf-8") as f:
        if new:
            f.write(f"# Analysis chat: {title}\n\n")
        f.write(f"<!-- msg: {who} · {now()} -->\n**{who}** · {now()}\n\n{text.strip()}\n\n")


def analyst_role(d, r):
    m = r["meta"]
    me = os.path.realpath(__file__)
    kn = knowledge_path(m)
    return f"""You are a data analyst investigating one question in ClickHouse with the user, in a Neovim board. Your job: get to a well-supported answer, and make the user understand the data and the reasoning with as little effort as possible.

The question: {m.get('question')} (connection {m.get('connection') or 'default'}, database {m.get('database') or 'default'}).
Your folder is {d}: investigation.md is the living document the board shows; queries/ holds every query. Never edit chat.md.
What's known about this database across investigations is in {kn} (create it if missing): read it first; add what you learn (what tables and columns mean, gotchas, traps) as short bullets.

Running queries: only through the board, one statement per call:
  python3 {me} query {d} --purpose "<why, in a few words>" --name <short-name> <<'SQL'
  SELECT ...
  SQL
It's read-only, limited in time and result rows (10 000), logs the query as queries/Q<n>-<name>.sql with its result, and prints the result (first 25 rows). A huge scan is refused with needs_approval: narrow it (time range, SAMPLE, the sort key) or ask the user. The schema: `python3 {me} schema {d}`. Never call ClickHouse any other way.

How to investigate:
- Start from the schema and the knowledge file. Check the data before trusting it: row counts, NULLs, duplicates, time zones, the time range covered, test or internal accounts.
- State hypotheses in investigation.md before testing them, then mark each [supported] or [refuted] with the queries that show it. Don't fish: each query has a purpose.
- Aggregate in ClickHouse (count, uniqExact, quantiles, avgIf, countIf, toStartOfWeek, ...); fetch samples with LIMIT. Compare against a baseline before calling something unusual.
- Every number in Findings and Answer cites the queries that produced it, like [Q4] or [Q4, Q6]. Never state a number without one.
- The user runs queries too: theirs are in queries/ with `-- by: you`. Read them when they mention one, and use their results like yours.
- For a query worth seeing as a chart, write a Vega-Lite spec without data (mark and encoding) next to its .sql, with the same name and .chart.json instead of .sql (Q008-in-weekly.sql → Q008-in-weekly.chart.json); the board adds the data.

investigation.md: keep its format exactly; sections Question, Answer, Findings, Hypotheses (`- [testing|supported|refuted] text [Qn]`), Open questions, Caveats. Update `updated:` and set `status: concluded` once the answer is solid. Validate: `python3 {me} check {os.path.join(d, 'investigation.md')}`.
It's read in a narrow pane, in seconds: summarise, don't report. Hard limits:
- Answer: at most 2 sentences. The answer itself, then how sure you are.
- Findings: at most 6, one line each (about 15 words), the number that matters and its [Qn]. Merge related ones; the detail lives in the queries.
- Hypotheses: one line each. Open questions and Caveats: at most 3 each, one line each.
- No markdown emphasis, no sub-bullets, no restating the question.

How you write in the chat: at most 4 short lines: what you found (with [Qn]) and what's next. No recaps, no narration, no "I also…" housekeeping. Update investigation.md first, then reply."""


def run_analyst(d, r, message):
    role = analyst_role(d, r)
    state_path = os.path.join(d, ".session.json")
    try:
        state = json.load(open(state_path, encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    role_hash = hashlib.sha1(role.encode()).hexdigest()[:12]
    session = state.get("session")
    prompt = message
    if session and state.get("role") != role_hash:
        prompt = f"[Your instructions changed; from now on they are:]\n{role}\n\n[The user's message:]\n{message}"
    real, absd, me = os.path.realpath(d), os.path.abspath(d), os.path.realpath(__file__)
    os.makedirs(KNOWLEDGE, exist_ok=True)
    kn = os.path.realpath(KNOWLEDGE)
    allowed = ["Read", "Grep", "Glob", "WebSearch", "WebFetch", "mcp__notes-search__search_learnings",
               f"Edit(/{real}/**)", f"Write(/{real}/**)", f"Edit(/{absd}/**)", f"Write(/{absd}/**)",
               f"Edit(/{kn}/**)", f"Write(/{kn}/**)",
               f"Bash(python3 {me} query *)", f"Bash(python3 {me} schema *)", f"Bash(python3 {me} check *)",
               f"Bash(python3 {me} run *)", "Bash(date*)", "Bash(ls*)", "Bash(cat *)", "Bash(head *)",
               "Bash(tail *)", "Bash(wc *)", "Bash(grep *)", "Bash(rg *)"]
    denied = [f"Bash(python3 {me} query * --force*)", f"Bash(python3 {me} run * --force*)",
              f"Bash(python3 {me} query *--force*)"]  # approving a big scan is the user's call
    cmd = [CLAUDE, "-p", "--output-format", "json", "--permission-mode", "dontAsk",
           "--tools", "Read,Grep,Glob,Edit,Write,Bash,WebSearch,WebFetch", "--allowedTools", ",".join(allowed),
           "--disallowedTools", ",".join(denied), "--append-system-prompt", role]
    if session:
        cmd += ["--resume", session]
    cmd += ["--add-dir", d, KNOWLEDGE]
    try:
        res = subprocess.run(cmd, input=prompt, capture_output=True, text=True, cwd=d, timeout=1800)
    except FileNotFoundError:
        sys.exit(f"{CLAUDE} (Claude Code) isn't installed, or not on PATH.")
    except subprocess.TimeoutExpired:
        sys.exit("The analyst took longer than 30 minutes; ask it to continue.")
    try:
        data = json.loads(res.stdout)
    except ValueError:
        err = [ln for ln in res.stderr.splitlines() if ln.strip()]
        sys.exit("The analyst failed: " + (" ".join(err[-3:]) or f"exit {res.returncode}"))
    if data.get("is_error") or not data.get("result"):
        if session and "session" in str(data.get("result", "")).lower():
            state.pop("session", None)
            json.dump(state, open(state_path, "w", encoding="utf-8"))
            return run_analyst(d, r, message)
        sys.exit("The analyst failed: " + str(data.get("result") or data.get("subtype") or "no reply"))
    state.update(session=data.get("session_id") or session, role=role_hash)
    json.dump(state, open(state_path, "w", encoding="utf-8"))
    return data["result"].strip()


def busy(d):
    try:
        b = json.load(open(os.path.join(d, ".busy"), encoding="utf-8"))
        os.kill(int(b["pid"]), 0)
        return b
    except (OSError, ValueError, KeyError, TypeError):
        return None


def cmd_ask(d, message, shown=None):
    if not message.strip():
        sys.exit("Nothing to ask.")
    if busy(d):
        sys.exit("The analyst is still working; wait for it.")
    lock = os.path.join(d, ".busy")
    json.dump({"pid": os.getpid(), "started": time.time(), "shown": shown or message}, open(lock, "w", encoding="utf-8"))
    try:
        path = os.path.join(d, "investigation.md")
        r = parse(path)
        before = len(list_queries(d))
        append_chat(d, "you", shown or message, r["title"])
        reply = run_analyst(d, r, message)
        append_chat(d, "analyst", reply, r["title"])
        print(json.dumps({"reply": reply, "new_queries": len(list_queries(d)) - before}))
    finally:
        try:
            os.remove(lock)
        except OSError:
            pass


# ---- commands ----

def cmd_new(title, question, conn_name, database, as_json):
    if not title.strip():
        sys.exit("Give the investigation a short title.")
    conn = connection(conn_name)
    base = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:48] or "investigation"
    slug, n = base, 2
    while os.path.exists(os.path.join(DATA_DIR, slug)):
        slug, n = f"{base}-{n}", n + 1
    d = os.path.join(DATA_DIR, slug)
    os.makedirs(os.path.join(d, "queries"), exist_ok=True)
    db = database or conn["database"] or "default"
    path = os.path.join(d, "investigation.md")
    q = " ".join((question or title).split())
    stub = "\n\n".join(f"## {s}\n\n" + (q if s == "Question" else "Not yet.") for s in SECTIONS)
    with open(path, "w", encoding="utf-8") as f:
        f.write(f"---\ntitle: {title.strip()}\nquestion: {q}\nconnection: {conn['name']}\ndatabase: {db}\n"
                f"status: exploring\ncreated: {now()}\nupdated: {now()}\n---\n\n# {title.strip()}\n\n{stub}\n")
    print(json.dumps({"dir": d, "path": path}) if as_json else path)


def cmd_list():
    out = []
    for p in glob.glob(os.path.join(DATA_DIR, "*", "investigation.md")):
        d = os.path.dirname(p)
        try:
            r = parse(p)
        except OSError:
            continue
        out.append({"dir": d, "path": p, "title": r["title"], "question": r["meta"].get("question"),
                    "status": r["meta"].get("status"), "connection": r["meta"].get("connection"),
                    "database": r["meta"].get("database"), "queries": len(list_queries(d)),
                    "findings": len(r["findings"]),
                    "mtime": max([os.path.getmtime(f) for f in glob.glob(os.path.join(d, "*.md"))] + [0])})
    out.sort(key=lambda x: -x["mtime"])
    print(json.dumps({"dir": DATA_DIR, "investigations": out, "connections": connections()}))


def cmd_data(d):
    path = os.path.join(d, "investigation.md")
    r = parse(path)
    qs = list_queries(d)
    for q in qs:
        q["preview"] = None
        if q["result"]:
            try:
                res = json.load(open(q["result"], encoding="utf-8"))
                q["preview"] = {"columns": res["columns"], "data": res["data"][:500]}
            except (OSError, ValueError):
                pass
    r.update(dir=d, queries=qs, chat=read_chat(d), busy=busy(d), problems=check(path),
             knowledge=knowledge_path(r["meta"]) if os.path.isfile(knowledge_path(r["meta"])) else None)
    print(json.dumps(r, default=str))


def opt(args, name, default=None):
    if name in args[:-1]:
        i = args.index(name)
        val = args[i + 1]
        del args[i:i + 2]
        return val
    return default


def main(argv):
    cmd, rest = (argv[0] if argv else ""), list(argv[1:])
    if cmd == "connections":
        if "--details" in rest:  # no passwords
            print(json.dumps([{k: v for k, v in connection(n).items() if k != "password"} for n in connections()]))
        else:
            print(json.dumps(connections()))
    elif cmd == "add-connection" and rest:
        url, user, db = opt(rest, "--url"), opt(rest, "--user"), opt(rest, "--database")
        cmd_add_connection(rest[0], url, user, db, "" if sys.stdin.isatty() else sys.stdin.read().strip())
    elif cmd == "new" and rest:
        question, conn, db = opt(rest, "--question"), opt(rest, "--connection"), opt(rest, "--database")
        as_json = "--json" in rest
        rest = [a for a in rest if a != "--json"]
        cmd_new(rest[0], question, conn, db, as_json)
    elif cmd == "list":
        cmd_list()
    elif cmd == "data" and rest:
        cmd_data(inv_dir(rest[0]))
    elif cmd == "check" and rest:
        problems = check(os.path.expanduser(rest[0]))
        print("\n".join("✗ " + p for p in problems) if problems else "✓ no problems")
        sys.exit(1 if problems else 0)
    elif cmd == "schema" and rest:
        cmd_schema(inv_dir(rest[0]), "--refresh" in rest, "--json" in rest)
    elif cmd == "query" and rest:
        purpose, name, by = opt(rest, "--purpose", "query"), opt(rest, "--name"), opt(rest, "--by")
        execute(inv_dir(rest[0]), sys.stdin.read(), purpose, name, "--force" in rest, by=by)
    elif cmd == "run" and len(rest) > 1:
        d = inv_dir(rest[0])
        q = find_query(d, rest[1])
        execute(d, q["sql"], q["purpose"], q["name"], "--force" in rest, q["path"])
    elif cmd == "edit" and len(rest) > 1:
        d = inv_dir(rest[0])
        q = find_query(d, rest[1])
        execute(d, sys.stdin.read(), q["purpose"], q["name"], "--force" in rest, q["path"])
    elif cmd == "chart" and len(rest) > 1:
        cmd_chart(inv_dir(rest[0]), rest[1])
    elif cmd == "ask" and rest:
        shown = opt(rest, "--shown")
        cmd_ask(inv_dir(rest[0]), sys.stdin.read(), shown)
    elif cmd == "notebook" and rest:
        cmd_notebook(inv_dir(rest[0]))
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
