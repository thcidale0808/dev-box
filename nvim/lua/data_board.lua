-- Data board (Space fd): investigate a question in ClickHouse with an analyst agent, and see the reasoning:
-- every finding cites the queries behind it, every query is saved with its result. Backend: ~/.config/data/data.py.
--
--  ┌ 1 Investigation ────────┬ 3 Queries ───────────────┬ 5 Analyst ─────────┐
--  │ question, answer,       │ Q4 churn by country  30r │                    │
--  │ findings [Q4], hypo-    ├ 4 Result · Q4 ───────────┤                    │
--  │ theses ✓ ✗ ?, caveats   │ table, then a text chart │                    │
--  ├ 2 Schema ───────────────┤ (bars, sparklines)       │ you ›              │
--  └─────────────────────────┴──────────────────────────┴────────────────────┘
--
-- Everything stays in ~/notes/data/<slug>/: investigation.md, queries/Q<n>-<name>.sql (+ .json/.md results,
-- .chart.json, .html), chat.md. What's learned about a database is kept in ~/notes/data/_knowledge/.
--
--   Enter  on a finding or hypothesis: show its query · on a query: its result
--   c  message the analyst        a  ask about what's under the cursor     w  why? (the evidence for a finding)
--   e  edit the query's SQL       R  run it again (approves a held-back big scan)
--   v  chart in the browser       C  next text chart (auto / bars / lines / none)
--   s  refresh the schema         K  the database's knowledge file     E  edit investigation.md
--   x  export as a notebook       z  zoom      1-5 jump      p  another investigation     ?  keys     q  close

local M = {}
local SCRIPT = vim.fn.expand("~/.config/data/data.py")
local ns = vim.api.nvim_create_namespace("data_board")
local SPIN = { "⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏" }
local ORDER = { "inv", "schema", "queries", "result", "chat", "input" }
local TITLES = { inv = "Investigation", schema = "Schema", queries = "Queries", result = "Result", chat = "Analyst" }
local HYP = { supported = { "✓", "DBGood" }, refuted = { "✗", "DBBad" }, testing = { "?", "DBWarn" }, open = { "·", "DBDim" } }
local CHART_MODES = { "auto", "bars", "lines", "none" }
local BLOCKS = { "▏", "▎", "▍", "▌", "▋", "▊", "▉", "█" }
local SPARK = { "▁", "▂", "▃", "▄", "▅", "▆", "▇", "█" }
local D -- the open board

local function set_hl()
  local hl = vim.api.nvim_set_hl
  hl(0, "DBTitle", { fg = "#7aa2f7", bold = true })
  hl(0, "DBDim", { fg = "#565f89", italic = true })
  hl(0, "DBFaint", { fg = "#565f89" })
  hl(0, "DBYou", { fg = "#7aa2f7", bold = true })
  hl(0, "DBAgent", { fg = "#7dcfff", bold = true })
  hl(0, "DBGood", { fg = "#9ece6a", bold = true })
  hl(0, "DBBad", { fg = "#f7768e", bold = true })
  hl(0, "DBWarn", { fg = "#e0af68", bold = true })
  hl(0, "DBRef", { fg = "#bb9af7", bold = true })
  hl(0, "DBHead", { fg = "#7aa2f7", bold = true, underline = true })
  hl(0, "DBNum", { fg = "#ff9e64" })
  hl(0, "DBBar", { fg = "#7aa2f7" })
  hl(0, "DBAnswer", { fg = "#c0caf5", bold = true })
  hl(0, "DBChanged", { fg = "#ff9e64", bold = true })
end

-- ---------------------------------------------------------------------------
-- Helpers
-- ---------------------------------------------------------------------------

local function valid(win) return win and vim.api.nvim_win_is_valid(win) end
local function alive(d) return d and d == D and not d.closed and vim.api.nvim_tabpage_is_valid(d.tab) end
local function nonil(v) if v == vim.NIL then return nil end return v end
local function python() return vim.fn.exepath("python3") ~= "" and vim.fn.exepath("python3") or "python3" end
local function err_of(res) return vim.trim((res.stderr ~= "" and res.stderr) or res.stdout or "failed") end
local function lines_of(t) return vim.split(t or "", "\n", { plain = true }) end
local function w(s) return vim.fn.strdisplaywidth(s) end

local function ago(ts)
  if not ts then return "" end
  local s = os.time() - math.floor(ts)
  if s < 90 then return "just now" end
  if s < 3600 then return math.floor(s / 60) .. " min ago" end
  if s < 86400 then return math.floor(s / 3600) .. " h ago" end
  return math.floor(s / 86400) .. " d ago"
end

local function elapsed(started)
  local s = os.time() - math.floor(started)
  return s < 60 and (s .. "s") or (math.floor(s / 60) .. "m" .. string.format("%02d", s % 60) .. "s")
end

local function scratch(name, ft)
  local buf = vim.api.nvim_create_buf(false, true)
  vim.bo[buf].bufhidden = "wipe"
  pcall(vim.api.nvim_buf_set_name, buf, name)
  if ft then vim.bo[buf].filetype = ft end
  vim.bo[buf].modifiable = false
  return buf
end

local function put(buf, lines)
  vim.bo[buf].modifiable = true
  vim.api.nvim_buf_set_lines(buf, 0, -1, false, lines)
  vim.bo[buf].modifiable = false
  vim.api.nvim_buf_clear_namespace(buf, ns, 0, -1)
end

local function mark(buf, row, col, end_col, group)
  pcall(vim.api.nvim_buf_set_extmark, buf, ns, row, col, { end_col = end_col, hl_group = group, priority = 200 })
end

local function mark_line(buf, row, group)
  pcall(vim.api.nvim_buf_set_extmark, buf, ns, row, 0, { end_row = row + 1, hl_group = group, priority = 200 })
end

local function win_opts(win, o)
  local wo = vim.wo[win]
  wo.number, wo.relativenumber, wo.signcolumn, wo.foldcolumn = false, false, "no", "0"
  wo.cursorline, wo.wrap, wo.linebreak, wo.spell, wo.list = o.cursorline or false, o.wrap ~= false, true, false, false
  wo.conceallevel = 2
  wo.winfixwidth, wo.winfixheight = o.fixw or false, o.fixh or false
end

local function backend(args, stdin, cb, opts)
  local cmd = { python(), SCRIPT }
  vim.list_extend(cmd, args)
  return vim.system(cmd, vim.tbl_extend("force", { text = true, stdin = stdin }, opts or {}),
    function(res) vim.schedule(function() cb(res) end) end)
end

local function wrap(text, width)
  local out = {}
  for _, para in ipairs(lines_of(text)) do
    local line = ""
    for word in para:gmatch("%S+") do
      if line ~= "" and w(line .. " " .. word) > width then
        table.insert(out, line)
        line = word
      else
        line = line == "" and word or (line .. " " .. word)
      end
    end
    table.insert(out, line)
  end
  return out
end

local function width_of(name) return valid(D.wins[name]) and vim.api.nvim_win_get_width(D.wins[name]) or 60 end

local function busy()
  if D.job then return D.job end
  local b = nonil(D.data.busy)
  return b and { started = b.started, text = b.shown or "" } or nil
end

local function query_by_id(id)
  for _, q in ipairs(D.data.queries or {}) do if q.id == id then return q end end
end

-- ---------------------------------------------------------------------------
-- Text charts and tables
-- ---------------------------------------------------------------------------

local function is_num(t) return t:match("^Nullable%(") and is_num(t:match("^Nullable%((.*)%)$")) or t:match("^U?Int") or t:match("^Float") or t:match("^Decimal") end
local function is_time(t) return t:match("Date") ~= nil end
local function num(v) return tonumber(nonil(v)) end

local function fmt_num(v)
  local n = num(v)
  if not n then return tostring(nonil(v) or "∅") end
  if math.abs(n) >= 1e6 then return string.format("%.2fM", n / 1e6) end
  if math.abs(n) >= 1e4 then return string.format("%.1fk", n / 1e3) end
  if n == math.floor(n) then return tostring(math.floor(n)) end
  return string.format("%.2f", n)
end

local function bar(value, max, width)
  if not value or max <= 0 then return "" end
  local cells = value / max * width
  local full = math.floor(cells)
  local part = math.floor((cells - full) * 8)
  return string.rep("█", full) .. (part > 0 and BLOCKS[part] or "")
end

local function spark(values, slo, shi)
  local lo, hi = math.huge, -math.huge
  for _, v in ipairs(values) do if v then lo, hi = math.min(lo, v), math.max(hi, v) end end
  local own_lo, own_hi = lo, hi
  if slo then lo, hi = slo, shi end -- a shared scale, so groups compare
  local out = {}
  for _, v in ipairs(values) do
    if not v then table.insert(out, " ")
    elseif hi == lo then table.insert(out, SPARK[4])
    else table.insert(out, SPARK[math.floor((v - lo) / (hi - lo) * 7) + 1]) end
  end
  return table.concat(out), own_lo, own_hi
end

-- A text chart of a result: sparklines per series for time data, bars for categories.
local function text_chart(cols, data, mode, width)
  if mode == "none" or #data < 2 then return {} end
  local tcol, ncols, ccol = nil, {}, nil
  for i, c in ipairs(cols) do
    if is_time(c.type) and not tcol then tcol = i
    elseif is_num(c.type) then table.insert(ncols, i)
    elseif not ccol then ccol = i end
  end
  if #ncols == 0 then return {} end
  local out = {}
  local want_lines = mode == "lines" or (mode == "auto" and tcol)
  if want_lines and (tcol or #data > 3) then
    local y = ncols[#ncols] -- the last numeric column is usually the measure (counts come first)
    local series, order = {}, {}
    if ccol then
      for _, row in ipairs(data) do
        local key = tostring(nonil(row[ccol]) or "∅")
        if not series[key] then series[key] = {}; table.insert(order, key) end
        table.insert(series[key], num(row[y]))
      end
    else -- no category: one sparkline per numeric column
      for _, i in ipairs(ncols) do
        local key = cols[i].name
        series[key] = {}
        table.insert(order, key)
        for _, row in ipairs(data) do table.insert(series[key], num(row[i])) end
      end
    end
    if #order > 10 then order = vim.list_slice(order, 1, 10) end
    local label_w = 0
    for _, k in ipairs(order) do label_w = math.max(label_w, math.min(w(k), 14)) end
    table.insert(out, { text = "  " .. (ccol and (cols[y].name .. " by " .. cols[ccol].name) or "trend")
      .. (tcol and (" over " .. cols[tcol].name) or ""), hl = "DBFaint" })
    local glo, ghi = nil, nil
    if ccol then -- groups of one measure: one scale for all, so a spike stands out
      glo, ghi = math.huge, -math.huge
      for _, k in ipairs(order) do
        for _, v in ipairs(series[k]) do if v then glo, ghi = math.min(glo, v), math.max(ghi, v) end end
      end
    end
    for _, k in ipairs(order) do
      local s, lo, hi = spark(series[k], glo, ghi)
      local label = vim.fn.strcharpart(k, 0, 14)
      table.insert(out, { text = string.format("  %-" .. label_w .. "s %s  %s–%s", label, s, fmt_num(lo), fmt_num(hi)),
        hl = "DBBar", hl_from = 3 + label_w, hl_to = 3 + label_w + #s })
    end
    return out
  end
  if ccol or #data <= 40 then
    local y = ncols[#ncols]
    local max = 0
    for _, row in ipairs(data) do max = math.max(max, num(row[y]) or 0) end
    local rows = vim.list_slice(data, 1, 30)
    local label_w = 0
    for _, row in ipairs(rows) do
      label_w = math.max(label_w, math.min(w(tostring(nonil(row[ccol or 1]) or "∅")), 18))
    end
    local bar_w = math.max(10, width - label_w - 14)
    table.insert(out, { text = "  " .. cols[y].name .. (ccol and (" by " .. cols[ccol].name) or ""), hl = "DBFaint" })
    for _, row in ipairs(rows) do
      local label = vim.fn.strcharpart(tostring(nonil(row[ccol or 1]) or "∅"), 0, 18)
      local b = bar(num(row[y]), max, bar_w)
      local pad = label_w - w(label)
      table.insert(out, { text = "  " .. label .. string.rep(" ", pad) .. " " .. b .. " " .. fmt_num(row[y]),
        hl = "DBBar", hl_from = 3 + #label + pad, hl_to = 3 + #label + pad + #b })
    end
  end
  return out
end

-- SQL laid out for reading in a narrow pane: a line per clause, long lines wrapped at spaces and commas.
local CLAUSES = { "SELECT", "FROM", "WHERE", "PREWHERE", "GROUP BY", "HAVING", "ORDER BY", "LIMIT", "UNION ALL",
  "SETTINGS", "SAMPLE" }
local JOIN_WORDS = { INNER = true, LEFT = true, RIGHT = true, FULL = true, CROSS = true, ANY = true, ALL = true,
  ARRAY = true, SEMI = true, ANTI = true, OUTER = true, ASOF = true, GLOBAL = true }

local function sql_lines(sql, width)
  local text = sql
  if not text:find("\n") then -- one long line: break it before each clause
    for _, kw in ipairs(CLAUSES) do
      text = text:gsub("%s+(" .. kw:gsub(" ", "%%s+") .. ")%s", function(k) return "\n" .. k:upper() .. " " end)
    end
    -- a join starts a line at its first word: INNER JOIN, LEFT ANY JOIN, ARRAY JOIN …
    local words, out_words = vim.split(text, " ", { plain = true }), {}
    for i, word in ipairs(words) do
      local up = word:upper()
      local starts = (JOIN_WORDS[up] or up == "JOIN") and not JOIN_WORDS[(words[i - 1] or ""):upper()]
        and (up == "JOIN" or (function()
          for j = i + 1, math.min(i + 3, #words) do
            local u = words[j]:upper()
            if u == "JOIN" then return true end
            if not JOIN_WORDS[u] then return false end
          end
          return false
        end)())
      table.insert(out_words, (starts and i > 1) and ("\n" .. word) or word)
    end
    text = table.concat(out_words, " "):gsub(" \n", "\n")
  end
  local out = {}
  for _, line in ipairs(vim.split(text, "\n", { plain = true })) do
    local indent = line:match("^%s*")
    local cont = indent .. "    "
    local rest = line
    while w(rest) > width do
      local cut
      for i = math.min(#rest, width), math.floor(width / 3), -1 do
        local ch = rest:sub(i, i)
        if ch == " " or ch == "," then cut = i; break end
      end
      cut = cut or width
      table.insert(out, (rest:sub(1, cut):gsub("%s+$", "")))
      rest = cont .. rest:sub(cut + 1):gsub("^%s+", "")
    end
    table.insert(out, rest)
  end
  return out
end

local function table_lines(cols, data, max_rows)
  local widths, out = {}, {}
  for i, c in ipairs(cols) do widths[i] = math.min(math.max(w(c.name), 3), 28) end
  local shown = vim.list_slice(data, 1, max_rows)
  local cells = {}
  for r, row in ipairs(shown) do
    cells[r] = {}
    for i, c in ipairs(cols) do
      local v = nonil(row[i])
      local s = v == nil and "∅" or (type(v) == "table" and vim.json.encode(v) or tostring(v))
      if is_num(c.type) and num(v) and not tostring(v):match("^%-?%d+$") then s = string.format("%.4g", num(v)) end
      s = s:gsub("\n", " ")
      if w(s) > 28 then s = vim.fn.strcharpart(s, 0, 27) .. "…" end
      cells[r][i] = s
      widths[i] = math.max(widths[i], w(s))
    end
  end
  local function fmt_row(vals, numeric)
    local parts = {}
    for i, s in ipairs(vals) do
      local pad = string.rep(" ", widths[i] - w(s))
      table.insert(parts, numeric[i] and (pad .. s) or (s .. pad))
    end
    return " " .. table.concat(parts, "  ")
  end
  local numeric = {}
  for i, c in ipairs(cols) do numeric[i] = is_num(c.type) end
  local names = {}
  for i, c in ipairs(cols) do names[i] = c.name end
  table.insert(out, { text = fmt_row(names, numeric), hl = "DBHead" })
  for r = 1, #shown do table.insert(out, { text = fmt_row(cells[r], numeric) }) end
  if #data > #shown then table.insert(out, { text = string.format(" … %d more rows (v charts all of them)", #data - #shown), hl = "DBDim" }) end
  return out
end

-- ---------------------------------------------------------------------------
-- Panes
-- ---------------------------------------------------------------------------

local function winbar(name, right)
  if not valid(D.wins[name]) then return end
  local idx = 0
  for i, n in ipairs(ORDER) do if n == name then idx = i end end
  local dot = D.changed[name] and " %#DBChanged#● updated%*" or ""
  vim.wo[D.wins[name]].winbar = " %#DBFaint#" .. idx .. "%* %#DBTitle#" .. TITLES[name] .. "%*" .. dot
    .. "%=%#DBDim#" .. (right or ""):gsub("%%", "%%%%") .. " "
end

local function render_inv()
  local d, s = D.data, D.data.sections
  local lines, hls, rows = {}, {}, {}
  local ww = width_of("inv") - 2
  local function add(text, group, item)
    table.insert(lines, text)
    if group then table.insert(hls, { #lines - 1, group }) end
    if item then rows[#lines] = item end
  end
  local function head(t) add(""); add(t, "DBTitle") end
  for _, l in ipairs(wrap("❓ " .. (nonil(d.meta.question) or ""), ww)) do add(l, "DBWarn") end
  head("Answer")
  local ans = vim.trim(s.Answer or "")
  if ans == "" or ans:lower():match("^not yet") then add("Not yet.", "DBDim") else
    for _, l in ipairs(wrap(ans, ww)) do add(l, "DBAnswer") end
  end
  head("Findings")
  if #d.findings == 0 then add("None yet.", "DBDim") end
  for i, f in ipairs(d.findings) do
    for k, l in ipairs(wrap(f.text, ww - 3)) do add((k == 1 and (i .. ". ") or "   ") .. l, nil, { kind = "finding", f = f, i = i }) end
  end
  head("Hypotheses")
  if #d.hypotheses == 0 then add("None yet.", "DBDim") end
  for _, h in ipairs(d.hypotheses) do
    local icon = HYP[h.status] or HYP.open
    for k, l in ipairs(wrap(h.text, ww - 3)) do
      add((k == 1 and (icon[1] .. " ") or "  ") .. l, nil, { kind = "hypothesis", h = h, icon = icon })
    end
  end
  for _, sec in ipairs({ "Open questions", "Caveats" }) do
    local t = vim.trim(s[sec] or "")
    if t ~= "" and not t:lower():match("^not yet") and not t:lower():match("^none") then
      head(sec)
      for _, l in ipairs(lines_of(t)) do for _, x in ipairs(wrap(l, ww)) do add(x) end end
    end
  end
  put(D.bufs.inv, lines)
  for _, h in ipairs(hls) do mark_line(D.bufs.inv, h[1], h[2]) end
  for r, item in pairs(rows) do
    local line = lines[r]
    if item.kind == "hypothesis" and line:sub(1, #item.icon[1]) == item.icon[1] then
      mark(D.bufs.inv, r - 1, 0, #item.icon[1], item.icon[2])
    end
    for s_, e_ in line:gmatch("()%[Q%d+[^%]]*%]()") do mark(D.bufs.inv, r - 1, s_ - 1, e_ - 1, "DBRef") end
    if item.kind == "finding" then
      local n = line:match("^(%d+%.)")
      if n then mark(D.bufs.inv, r - 1, 0, #n, "DBRef") end
    end
  end
  D.inv_rows = rows
  local st = nonil(d.meta.status) or "exploring"
  winbar("inv", (st == "concluded" and "✓ concluded" or "exploring") .. " · " .. (nonil(d.meta.connection) or "default")
    .. "/" .. (nonil(d.meta.database) or "?"))
end

local function render_schema()
  put(D.bufs.schema, lines_of(D.schema or "s loads the schema"))
  winbar("schema", "s refresh · K knowledge")
end

local function cur_query()
  if not valid(D.wins.queries) then return nil end
  return D.data.queries[vim.api.nvim_win_get_cursor(D.wins.queries)[1]]
end

local function render_queries()
  local lines = {}
  local qs = D.data.queries or {}
  for i, q in ipairs(qs) do
    local st = q.stats or {}
    local tag = nonil(st.pending) and "⏸ approve (R)" or ((st.rows and (st.rows .. "r") or "✗") .. (q.edited and " ✎" or ""))
    lines[i] = string.format("%-4s %s%s", q.id, q.by == "you" and "◆ " or "", q.purpose)
    q._tag = tag
  end
  if #qs == 0 then lines = { "No queries yet. n writes one yourself." } end
  put(D.bufs.queries, lines)
  for i, q in ipairs(qs) do
    mark(D.bufs.queries, i - 1, 0, #q.id, "DBRef")
    local st = q.stats or {}
    pcall(vim.api.nvim_buf_set_extmark, D.bufs.queries, ns, i - 1, 0, { virt_text_pos = "right_align",
      virt_text = { { q._tag .. (st.elapsed and string.format(" %.1fs", tonumber(st.elapsed) or 0) or ""),
        nonil(st.pending) and "DBWarn" or "DBFaint" } } })
  end
  winbar("queries", (#qs > 0 and (#qs .. " · ") or "") .. "n new · e edit · R run · v chart")
end

local function render_result()
  local q = cur_query()
  if not q then
    put(D.bufs.result, { "Select a query." })
    winbar("result", "")
    return
  end
  local lines, hls = {}, {}
  local function add(item)
    table.insert(lines, item.text)
    if item.hl then table.insert(hls, { #lines - 1, item.hl, item.hl_from, item.hl_to }) end
  end
  add({ text = " " .. q.purpose, hl = "DBTitle" })
  local sql = sql_lines(q.sql, width_of("result") - 3)
  local max_sql = D.sql_full and #sql or 14
  for i = 1, math.min(#sql, max_sql) do add({ text = " " .. sql[i], hl = "DBFaint" }) end
  if #sql > max_sql then add({ text = string.format(" … %d more lines (S shows all, e edits)", #sql - max_sql), hl = "DBDim" }) end
  add({ text = "" })
  local st, p = q.stats or {}, nonil(q.preview)
  if nonil(st.pending) then
    add({ text = string.format(" Not run: it would read about %s rows. R runs it anyway.", fmt_num(st.estimated_rows)), hl = "DBWarn" })
  elseif not p then
    add({ text = " No result: it failed or hasn't run. R runs it.", hl = "DBBad" })
  else
    local chart = text_chart(p.columns, p.data, CHART_MODES[D.chart_mode], width_of("result") - 4)
    if #chart > 0 then -- the shape first, then the rows
      for _, item in ipairs(chart) do add(item) end
      add({ text = "" })
    end
    for _, item in ipairs(table_lines(p.columns, p.data, 40)) do add(item) end
  end
  put(D.bufs.result, lines)
  for _, h in ipairs(hls) do
    if h[3] then mark(D.bufs.result, h[1], h[3] - 1, h[4] - 1, h[2]) else mark_line(D.bufs.result, h[1], h[2]) end
  end
  local info = nonil(st.pending) and "held back" or string.format("%s rows%s · %ss · read %s rows", st.rows or "?",
    nonil(st.truncated) and " (truncated)" or "", st.elapsed and string.format("%.2f", tonumber(st.elapsed) or 0) or "?",
    fmt_num(st.rows_read))
  winbar("result", q.id .. " · " .. info .. " · chart " .. CHART_MODES[D.chart_mode])
end

local function render_chat()
  local lines, hls = {}, {}
  local function add(s, group, len) table.insert(lines, s); if group then table.insert(hls, { #lines - 1, group, len }) end end
  local b = busy()
  if #(D.data.chat or {}) == 0 and not b then
    add("Ask the analyst anything about the data. It checks the schema and data quality, states hypotheses, runs "
      .. "read-only queries you can see and rerun, and cites them in every finding.", "DBDim")
    add("")
  end
  for _, e in ipairs(D.data.chat or {}) do
    local label = e.who == "you" and "you ›" or "analyst ›"
    local body = lines_of(e.text)
    if e.who == "you" then
      add(label .. " " .. body[1], "DBYou", #label)
      for i = 2, #body do add(body[i]) end
    else
      add(label, "DBAgent", #label)
      for _, x in ipairs(body) do add(x) end
    end
    add("")
  end
  D.spin_row = nil
  if b then
    local last = (D.data.chat or {})[#(D.data.chat or {})]
    if not (last and last.who == "you" and last.text == b.text) then
      add("you › " .. lines_of(b.text)[1], "DBYou", 5)
      add("")
    end
    D.spin_row = #lines
    add(SPIN[D.frame] .. " the analyst is working… " .. elapsed(b.started), "DBAgent")
  end
  put(D.bufs.chat, lines)
  for _, h in ipairs(hls) do
    if h[3] then mark(D.bufs.chat, h[1], 0, h[3], h[2]) else mark_line(D.bufs.chat, h[1], h[2]) end
  end
  if valid(D.wins.chat) and vim.api.nvim_get_current_win() ~= D.wins.chat then
    pcall(vim.api.nvim_win_set_cursor, D.wins.chat, { math.max(1, #lines), 0 })
    pcall(vim.api.nvim_win_call, D.wins.chat, function() vim.cmd("normal! zb") end)
  end
  winbar("chat", b and (SPIN[D.frame] .. " working") or "c message · a ask about this · w why?")
end

local function render()
  if not alive(D) then return end
  render_inv()
  render_schema()
  render_queries()
  render_result()
  render_chat()
end

-- ---------------------------------------------------------------------------
-- Data and actions
-- ---------------------------------------------------------------------------

local function stamp()
  local t = vim.fn.getftime(D.dir .. "/investigation.md") + vim.fn.getftime(D.dir .. "/chat.md")
  for _, f in ipairs(vim.fn.glob(D.dir .. "/queries/*", false, true)) do t = t + vim.fn.getftime(f) end
  return t
end

local function load(dir)
  local res = vim.system({ python(), SCRIPT, "data", dir }, { text = true }):wait()
  local ok, data = pcall(vim.json.decode, res.stdout or "")
  if res.code ~= 0 or not ok then
    vim.notify("Data: " .. err_of(res), vim.log.levels.ERROR)
    return nil
  end
  return data
end

local function reload(quiet, cb)
  local d = D
  backend({ "data", d.dir }, nil, function(res)
    if not alive(d) then return end
    local ok, data = pcall(vim.json.decode, res.stdout or "")
    if res.code ~= 0 or not ok then
      if not quiet then vim.notify("Data: " .. err_of(res), vim.log.levels.ERROR) end
      return
    end
    d.data, d.mtime = data, stamp()
    render()
    if cb then cb() end
  end)
end

local function load_schema(refresh)
  local d = D
  local args = { "schema", d.dir }
  if refresh then table.insert(args, "--refresh") end
  d.schema = "loading the schema…"
  render_schema()
  backend(args, nil, function(res)
    if not alive(d) then return end
    d.schema = res.code == 0 and res.stdout or ("Couldn't read the schema:\n" .. err_of(res))
    render_schema()
  end)
end

local function ask(text, shown)
  local d = D
  if busy() then return vim.notify("The analyst is still working; wait for it.") end
  d.job = { started = os.time(), text = shown or text }
  render_chat()
  local args = { "ask", d.dir }
  if shown then vim.list_extend(args, { "--shown", shown }) end
  backend(args, text, function(res)
    if not alive(d) then return end
    d.job = nil
    local ok, out = pcall(vim.json.decode, res.stdout or "")
    if res.code ~= 0 or not ok then vim.notify("Analyst: " .. err_of(res), vim.log.levels.ERROR)
    elseif (out.new_queries or 0) > 0 and vim.api.nvim_get_current_win() ~= d.wins.queries then d.changed.queries = true end
    reload(false, function()
      if (d.data.queries or {})[1] and valid(d.wins.queries) then -- show the latest query
        pcall(vim.api.nvim_win_set_cursor, d.wins.queries, { #d.data.queries, 0 })
        render_result()
      end
    end)
  end, { detach = true })
end

local function select_query(id)
  for i, q in ipairs(D.data.queries or {}) do
    if q.id == id then
      vim.api.nvim_win_set_cursor(D.wins.queries, { i, 0 })
      render_queries()
      render_result()
      return true
    end
  end
  vim.notify(id .. " isn't in queries/.")
end

local function run_query(force)
  local q = cur_query()
  if not q then return end
  local d = D
  local args = { "run", d.dir, q.id }
  if force then table.insert(args, "--force") end
  vim.notify("Running " .. q.id .. "…")
  backend(args, nil, function(res)
    if not alive(d) then return end
    local ok, out = pcall(vim.json.decode, res.stdout or "")
    if res.code ~= 0 or not ok then return vim.notify(err_of(res), vim.log.levels.ERROR) end
    if out.needs_approval then
      vim.ui.select({ "Run it", "Cancel" }, { prompt = out.message:gsub(" Narrow it.*", "") .. " Run it anyway?" },
        function(choice) if choice == "Run it" then run_query(true) end end)
      return
    end
    if out.error then vim.notify(q.id .. " failed: " .. out.error, vim.log.levels.ERROR)
    else vim.notify(string.format("%s: %d rows in %.2fs", q.id, out.total_rows, tonumber(out.stats.elapsed) or 0)) end
    reload(true, function() select_query(q.id) end)
  end)
end

local function edit_query()
  local q = cur_query()
  if not q then return end
  -- defined below; looked up at call time
  M._sql_editor(q.purpose, vim.split(q.sql, "\n", { plain = true }), q)
end

-- Write a query yourself: an SQL buffer; :w runs it (read-only, with the board's guards) and saves it as the next Q.
-- ---- Table/column browser and completion for the SQL editor ----

local SCHEMA = {} -- dir -> { database, tables = { { name, rows, columns = { { name, type, comment } } } } }

local function schema_json(dir, cb)
  if SCHEMA[dir] then return cb(SCHEMA[dir]) end
  backend({ "schema", dir, "--json" }, nil, function(res)
    local ok, s = pcall(vim.json.decode, res.stdout or "")
    if res.code == 0 and ok then SCHEMA[dir] = s end
    cb(SCHEMA[dir])
  end)
end

-- A completion source (nvim-cmp) of the database's tables and columns, for the SQL editor's buffer.
local cmp_registered = false
local function attach_completion(buf, dir)
  local ok, cmp = pcall(require, "cmp")
  if not ok then return end
  if not cmp_registered then
    local src = {}
    src.new = function() return setmetatable({}, { __index = src }) end
    src.get_keyword_pattern = function() return [[\k\+]] end
    src.complete = function(_, params, callback)
      local d = vim.b[params.context.bufnr].data_board_dir
      local sc = d and SCHEMA[d]
      if not sc then return callback({ items = {}, isIncomplete = false }) end
      local kinds = require("cmp").lsp.CompletionItemKind
      local items = {}
      for _, t in ipairs(sc.tables or {}) do
        table.insert(items, { label = t.name, kind = kinds.Class, detail = string.format("table · %s rows",
          t.rows and fmt_num(t.rows) or "?") })
        for _, c in ipairs(t.columns or {}) do
          table.insert(items, { label = c.name, kind = kinds.Field, detail = t.name .. " · " .. c.type,
            documentation = (c.comment ~= "" and c.comment) or nil })
        end
      end
      callback({ items = items, isIncomplete = false })
    end
    cmp.register_source("data_schema", src.new())
    cmp_registered = true
  end
  vim.b[buf].data_board_dir = dir
  vim.api.nvim_buf_call(buf, function()
    cmp.setup.buffer({ sources = { { name = "data_schema" }, { name = "buffer" } } })
  end)
end

-- The browser: tables (expand for their columns) beside the SQL; Enter on a column inserts it at the cursor.
local function open_browser(sql_win, dir)
  local bbuf = scratch("data://tables")
  vim.cmd("topleft 38vsplit")
  local bwin = vim.api.nvim_get_current_win()
  vim.api.nvim_win_set_buf(bwin, bbuf)
  win_opts(bwin, { cursorline = true, wrap = false, fixw = true })
  local open, rows = {}, {}
  local function render(sc)
    local lines, hls = {}, {}
    rows = {}
    if not sc then
      put(bbuf, { " loading the schema…" })
      return
    end
    for _, t in ipairs(sc.tables or {}) do
      local count = t.rows and fmt_num(t.rows) or ""
      table.insert(lines, string.format(" %s %s", open[t.name] and "▾" or "▸", t.name))
      rows[#lines] = { table = t.name }
      table.insert(hls, { #lines - 1, "DBTitle", count })
      if open[t.name] then
        for _, c in ipairs(t.columns or {}) do
          table.insert(lines, "    " .. c.name)
          rows[#lines] = { table = t.name, column = c.name, type = c.type }
          table.insert(hls, { #lines - 1, nil, c.type:gsub("LowCardinality%((.*)%)", "LC %1") })
        end
      end
    end
    put(bbuf, lines)
    for _, h in ipairs(hls) do
      if h[2] then mark(bbuf, h[1], 1, #lines[h[1] + 1], h[2]) end
      pcall(vim.api.nvim_buf_set_extmark, bbuf, ns, h[1], 0, { virt_text_pos = "right_align",
        virt_text = { { h[3] .. " ", "DBFaint" } } })
    end
    vim.wo[bwin].winbar = " %#DBTitle#Tables%* · " .. (sc.database or "") .. "%=%#DBDim#Enter insert · Tab SQL "
  end
  local function insert(text)
    if not valid(sql_win) then return end
    vim.api.nvim_set_current_win(sql_win)
    local row, col = unpack(vim.api.nvim_win_get_cursor(sql_win))
    local line = vim.api.nvim_get_current_line()
    local before = line:sub(1, col + 1)
    local sep = (before ~= "" and not before:match("[%s,(%.]$")) and ", " or ""
    vim.api.nvim_buf_set_text(0, row - 1, col + 1, row - 1, col + 1, { sep .. text })
    vim.api.nvim_win_set_cursor(sql_win, { row, col + 1 + #sep + #text - 1 })
  end
  local function on_enter()
    local r = rows[vim.api.nvim_win_get_cursor(bwin)[1]]
    if not r then return end
    if r.column then return insert(r.column) end
    open[r.table] = not open[r.table]
    render(SCHEMA[dir])
  end
  local o = { buffer = bbuf, nowait = true, silent = true }
  vim.keymap.set("n", "<CR>", on_enter, o)
  vim.keymap.set("n", "l", on_enter, o)
  vim.keymap.set("n", "o", on_enter, o)
  vim.keymap.set("n", "h", function() -- collapse the table under the cursor
    local r = rows[vim.api.nvim_win_get_cursor(bwin)[1]]
    if r then open[r.table] = false; render(SCHEMA[dir]) end
  end, o)
  vim.keymap.set("n", "i", function() -- insert the name under the cursor (table or column)
    local r = rows[vim.api.nvim_win_get_cursor(bwin)[1]]
    if r then insert(r.column or r.table) end
  end, o)
  vim.keymap.set("n", "<Tab>", function() if valid(sql_win) then vim.api.nvim_set_current_win(sql_win) end end, o)
  render(nil)
  schema_json(dir, function(sc)
    if not vim.api.nvim_buf_is_valid(bbuf) then return end
    if sc and #(sc.tables or {}) == 1 then open[sc.tables[1].name] = true end
    render(sc)
  end)
  vim.api.nvim_set_current_win(sql_win)
  return bwin, bbuf
end

-- The SQL editor: for a new query (purpose asked first), or an existing one (edit = the query): :w runs it.
local function sql_editor(purpose, prefill, edit)
  local d = D
  do
    vim.cmd("tabnew")
    local etab = vim.api.nvim_get_current_tabpage()
    local buf = vim.api.nvim_get_current_buf()
    vim.bo[buf].buftype = "acwrite"
    vim.bo[buf].bufhidden = "wipe"
    pcall(vim.api.nvim_buf_set_name, buf, edit and ("data://" .. edit.id .. ".sql") or "data://new-query.sql")
    vim.bo[buf].filetype = "sql"
    local tables = {}
    for t in (d.schema or ""):gmatch("\n## (%S+)") do table.insert(tables, t) end
    local head = { "-- " .. (edit and (edit.id .. " · ") or "") .. purpose,
      edit and "-- :w saves and reruns it in place (read-only) · q closes without changes"
        or "-- :w runs it (read-only) and adds it to the board · q closes without running",
      "-- tables and columns: the browser on the left (Tab), and completion as you type", "" }
    local nhead = #head
    vim.api.nvim_buf_set_lines(buf, 0, -1, false, vim.list_extend(vim.list_extend({}, head),
      prefill or { "SELECT ", "FROM ", "LIMIT 100" }))
    vim.bo[buf].modified = false
    pcall(vim.api.nvim_win_set_cursor, 0, { nhead + 1, 7 })
    local function back()
      if vim.api.nvim_buf_is_valid(buf) then vim.api.nvim_buf_delete(buf, { force = true }) end
      if vim.api.nvim_tabpage_is_valid(etab) then -- the browser is still there: close the editor's tab
        vim.api.nvim_set_current_tabpage(etab)
        pcall(vim.cmd, "tabclose")
      end
      if alive(d) then vim.api.nvim_set_current_tabpage(d.tab) end
    end
    local function run(force)
      local lines = vim.tbl_filter(function(l) return not l:match("^%s*%-%-") end, vim.api.nvim_buf_get_lines(buf, 0, -1, false))
      local sql = vim.trim(table.concat(lines, "\n"))
      if sql == "" then return vim.notify("Write a query first.") end
      local args = edit and { "edit", d.dir, edit.id } or { "query", d.dir, "--purpose", purpose, "--by", "you" }
      if force then table.insert(args, "--force") end
      vim.notify(edit and ("Running " .. edit.id .. "…") or "Running your query…")
      backend(args, sql, function(res)
        local ok, out = pcall(vim.json.decode, res.stdout or "")
        if res.code ~= 0 or not ok then return vim.notify(err_of(res), vim.log.levels.ERROR) end -- stay: fix and :w again
        if out.needs_approval and not force then
          return vim.ui.select({ "Run it", "Cancel" }, { prompt = (out.message:gsub(" Narrow it.*", "")) .. " Run it anyway?" },
            function(choice) if choice == "Run it" then run(true) end end)
        end
        if out.error then return vim.notify(out.id .. " failed (saved; fix it and :w again): " .. out.error, vim.log.levels.ERROR) end
        vim.bo[buf].modified = false
        back()
        local msg = string.format("%s: %d rows in %.2fs", out.id, out.total_rows or 0, tonumber(out.stats and out.stats.elapsed) or 0)
        if edit and alive(d) then -- findings that cite an edited query may no longer hold
          local cited = {}
          for i, f in ipairs(d.data.findings or {}) do
            if vim.tbl_contains(f.refs or {}, edit.id) then table.insert(cited, tostring(i)) end
          end
          if #cited > 0 then
            msg = msg .. string.format(". Findings %s cite %s: ask the analyst to recheck them (c).", table.concat(cited, ", "), edit.id)
          end
        end
        vim.notify(msg)
        if alive(d) then reload(true, function() select_query(out.id); vim.api.nvim_set_current_win(d.wins.result) end) end
      end)
    end
    vim.api.nvim_create_autocmd("BufWriteCmd", { buffer = buf, callback = function() run(false) end })
    vim.keymap.set("n", "q", back, { buffer = buf, nowait = true })
    -- the table/column browser beside the SQL, and completion of their names
    local sql_win = vim.api.nvim_get_current_win()
    local bwin, bbuf = open_browser(sql_win, d.dir)
    vim.keymap.set("n", "<Tab>", function() if valid(bwin) then vim.api.nvim_set_current_win(bwin) end end,
      { buffer = buf, nowait = true })
    vim.keymap.set("n", "q", back, { buffer = bbuf, nowait = true })
    schema_json(d.dir, function() if vim.api.nvim_buf_is_valid(buf) then attach_completion(buf, d.dir) end end)
    if not edit then vim.cmd("startinsert!") end
  end
end

M._sql_editor = sql_editor

local function new_query(prefill)
  vim.ui.input({ prompt = "Data board · your query · what is it for? " }, function(purpose)
    if purpose and vim.trim(purpose) ~= "" then sql_editor(purpose, prefill) end
  end)
end

local function chart()
  local q = cur_query()
  if not q then return end
  backend({ "chart", D.dir, q.id }, nil, function(res)
    if res.code ~= 0 then return vim.notify(err_of(res), vim.log.levels.ERROR) end
    vim.ui.open(vim.trim(res.stdout))
  end)
end

local function item_here()
  local win = vim.api.nvim_get_current_win()
  local row = vim.api.nvim_win_get_cursor(win)[1]
  if win == D.wins.inv then
    local it = D.inv_rows and D.inv_rows[row]
    if it and it.kind == "finding" then return "About finding " .. it.i .. " (\"" .. it.f.text .. "\"): ", it end
    if it and it.kind == "hypothesis" then return "About the hypothesis \"" .. it.h.text .. "\": ", it end
    return "About the investigation: "
  elseif win == D.wins.queries or win == D.wins.result then
    local q = cur_query()
    if q then return "About " .. q.id .. " (" .. q.purpose .. "): " end
  elseif win == D.wins.schema then
    local line = vim.api.nvim_buf_get_lines(D.bufs.schema, row - 1, row, false)[1] or ""
    local t = line:match("^## (%S+)") or line:match("^%- `([^`]+)`")
    if t then return "About " .. t .. ": " end
  end
end

local function focus_input(prefill)
  vim.api.nvim_set_current_win(D.wins.input)
  if prefill then
    local n = vim.api.nvim_buf_line_count(D.bufs.input)
    vim.api.nvim_buf_set_lines(D.bufs.input, n - 1, n, false, { "you › " .. prefill })
  end
  vim.cmd("startinsert!")
end

local function enter()
  local win = vim.api.nvim_get_current_win()
  if win == D.wins.inv then
    local it = D.inv_rows[vim.api.nvim_win_get_cursor(win)[1]]
    local refs = it and ((it.f and it.f.refs) or (it.h and it.h.refs)) or {}
    if #refs == 0 then return vim.notify("No query cited here.") end
    local function go(id) if id and select_query(id) then vim.api.nvim_set_current_win(D.wins.result) end end
    if #refs == 1 then return go(refs[1]) end
    vim.ui.select(refs, { prompt = "Which query?", format_item = function(id)
      local q = query_by_id(id)
      return id .. (q and ("  " .. q.purpose) or "")
    end }, go)
  elseif win == D.wins.queries then
    vim.api.nvim_set_current_win(D.wins.result)
  end
end

local function why()
  local prefix, it = item_here()
  if it and it.kind == "finding" then
    return ask("Why do you believe finding " .. it.i .. " (\"" .. it.f.text .. "\")? Show the evidence: which queries, "
      .. "what they returned, and how sure you are. If it doesn't hold up, fix investigation.md.",
      "Why finding " .. it.i .. "?")
  end
  focus_input(prefix or "Why ")
end

local function notebook()
  backend({ "notebook", D.dir }, nil, function(res)
    if res.code ~= 0 then return vim.notify(err_of(res), vim.log.levels.ERROR) end
    local path = vim.trim(res.stdout)
    vim.notify("Notebook: " .. vim.fn.fnamemodify(path, ":~") .. " (Space ri starts its kernel)")
    vim.cmd("tabnew " .. vim.fn.fnameescape(path))
  end)
end

local function zoom()
  local cw = vim.api.nvim_get_current_win()
  if D.zoom and valid(D.zoom) then return vim.api.nvim_win_close(D.zoom, true) end
  local name
  for n, win in pairs(D.wins) do if win == cw then name = n end end
  if not name or name == "input" then return end
  D.zoom = vim.api.nvim_open_win(D.bufs[name], true, { relative = "editor", row = 1, col = math.floor(vim.o.columns * 0.06),
    width = math.floor(vim.o.columns * 0.88), height = vim.o.lines - 5, border = "rounded", title = " " .. TITLES[name] .. " ",
    title_pos = "center", footer = " z / q close ", footer_pos = "right" })
  win_opts(D.zoom, { wrap = name ~= "result", cursorline = name == "queries" })
  local zw = D.zoom
  for _, lhs in ipairs({ "z", "q", "<Esc>" }) do
    vim.keymap.set("n", lhs, function() if valid(zw) then vim.api.nvim_win_close(zw, true) end end,
      { buffer = D.bufs[name], nowait = true, silent = true })
  end
  vim.api.nvim_create_autocmd("WinClosed", { pattern = tostring(zw), once = true, callback = function()
    vim.schedule(function() if alive(D) then D.zoom = nil; M._keys() end end)
  end })
end

local function help()
  local text = {
    " Enter  a finding or hypothesis: show its query · a query: its result",
    " c  message the analyst     a  ask about what's under the cursor     w  why? (evidence)",
    " n  write a query yourself    N  a copy of this one    e  edit this one (:w reruns it in place)    R  run it again",
    " v  chart in the browser    C  next text chart: auto / bars / lines / none    S  all of the SQL",
    " s  refresh the schema      K  the database's knowledge file     E  edit investigation.md",
    " x  export as a notebook    z  zoom    1-5  jump    p  another investigation    q  close",
  }
  local buf = vim.api.nvim_create_buf(false, true)
  vim.api.nvim_buf_set_lines(buf, 0, -1, false, text)
  vim.bo[buf].bufhidden = "wipe"
  local mw = 0
  for _, l in ipairs(text) do mw = math.max(mw, w(l)) end
  local win = vim.api.nvim_open_win(buf, true, { relative = "editor", row = math.floor((vim.o.lines - #text) / 2),
    col = math.floor((vim.o.columns - mw) / 2), width = mw + 1, height = #text, border = "rounded", title = " Keys ",
    title_pos = "center" })
  for _, lhs in ipairs({ "q", "<Esc>", "?" }) do
    vim.keymap.set("n", lhs, function() pcall(vim.api.nvim_win_close, win, true) end, { buffer = buf, nowait = true })
  end
end

-- ---------------------------------------------------------------------------
-- Board
-- ---------------------------------------------------------------------------

local function close()
  if D then D.closed = true end
  if D and D.timer then pcall(function() D.timer:stop(); D.timer:close() end) end
  if D and vim.api.nvim_tabpage_is_valid(D.tab) then
    vim.api.nvim_set_current_tabpage(D.tab)
    if #vim.api.nvim_list_tabpages() > 1 then vim.cmd("tabclose") else vim.cmd("enew") end
  end
  D = nil
end

local function go(name)
  if not valid(D.wins[name]) then return end
  vim.cmd("stopinsert")
  vim.api.nvim_set_current_win(D.wins[name])
  if name == "input" then vim.cmd("startinsert!") end
end

local function cycle(dir)
  local cw, names = vim.api.nvim_get_current_win(), {}
  for _, name in ipairs(ORDER) do if valid(D.wins[name]) then table.insert(names, name) end end
  local i = 1
  for k, name in ipairs(names) do if D.wins[name] == cw then i = k end end
  go(names[(i - 1 + dir) % #names + 1])
end

function M._keys()
  local function map(names, lhs, fn, mode)
    for _, name in ipairs(names) do
      vim.keymap.set(mode or "n", lhs, fn, { buffer = D.bufs[name], nowait = true, silent = true })
    end
  end
  local panes = { "inv", "schema", "queries", "result", "chat" }
  map(panes, "q", close)
  map(panes, "<Tab>", function() cycle(1) end)
  map(panes, "<S-Tab>", function() cycle(-1) end)
  for i = 1, 5 do map(panes, tostring(i), function() go(ORDER[i]) end) end
  map(panes, "c", function() focus_input() end)
  map(panes, "a", function() focus_input((item_here())) end)
  map(panes, "w", why)
  map(panes, "e", edit_query)
  map(panes, "n", function() new_query() end)
  map(panes, "N", function() -- start from the selected query
    local q = cur_query()
    new_query(q and vim.split(q.sql, "\n", { plain = true }) or nil)
  end)
  map(panes, "R", function() run_query(false) end)
  map(panes, "v", chart)
  map(panes, "C", function() D.chart_mode = D.chart_mode % #CHART_MODES + 1; render_result() end)
  map(panes, "S", function() D.sql_full = not D.sql_full; render_result() end)
  map(panes, "s", function() load_schema(true) end)
  map(panes, "K", function()
    local k = nonil(D.data.knowledge)
    if not k then return vim.notify("No knowledge file for this database yet: the analyst writes it as it learns.") end
    vim.cmd("tabnew " .. vim.fn.fnameescape(k))
  end)
  map(panes, "E", function() vim.cmd("tabnew " .. vim.fn.fnameescape(D.dir .. "/investigation.md")) end)
  map(panes, "x", notebook)
  map(panes, "z", zoom)
  map(panes, "?", help)
  map(panes, "r", function() reload() end)
  map(panes, "p", function() close(); M.open() end)
  map({ "inv", "queries" }, "<CR>", enter)
  map({ "input" }, "<Tab>", function() cycle(1) end, { "n", "i" })
  map({ "input" }, "<Esc>", function() vim.cmd("stopinsert"); go("queries") end, { "n", "i" })
  map({ "input" }, "q", close)
end

local function prompt_buf(name, prompt, on_send)
  local buf = vim.api.nvim_create_buf(false, true)
  vim.bo[buf].bufhidden = "wipe"
  vim.bo[buf].buftype = "prompt"
  pcall(vim.api.nvim_buf_set_name, buf, name)
  vim.fn.prompt_setprompt(buf, prompt)
  vim.fn.prompt_setcallback(buf, function(text)
    text = vim.trim(text or "")
    if text ~= "" then on_send(text) end
    vim.schedule(function()
      if vim.api.nvim_buf_is_valid(buf) and vim.api.nvim_buf_line_count(buf) > 1 then
        vim.api.nvim_buf_set_lines(buf, 0, -2, false, {})
      end
      vim.cmd("stopinsert")
      if alive(D) and valid(D.wins.chat) then vim.api.nvim_set_current_win(D.wins.chat) end
    end)
  end)
  return buf
end

local function open_inv(dir, first)
  local data = load(dir)
  if not data then return end
  vim.cmd("tabnew")
  D = { tab = vim.api.nvim_get_current_tabpage(), dir = dir, data = data, bufs = {}, wins = {}, changed = {},
    frame = 1, chart_mode = 1, inv_rows = {} }
  D.mtime = stamp()
  local d, bufs, wins = D, D.bufs, D.wins
  bufs.inv = scratch("data://investigation", "markdown")
  bufs.schema = scratch("data://schema", "markdown")
  bufs.queries = scratch("data://queries")
  bufs.result = scratch("data://result")
  bufs.chat = scratch("data://analyst", "markdown")
  bufs.input = prompt_buf("data://input", "you › ", function(text) ask(text) end)
  local empty = vim.api.nvim_get_current_buf()
  local function split(cmd, name)
    vim.cmd(cmd)
    wins[name] = vim.api.nvim_get_current_win()
    vim.api.nvim_win_set_buf(wins[name], bufs[name])
  end
  wins.inv = vim.api.nvim_get_current_win()
  vim.api.nvim_win_set_buf(wins.inv, bufs.inv)
  pcall(vim.api.nvim_buf_delete, empty, { force = true })
  split("rightbelow vsplit", "queries")
  split("rightbelow vsplit", "chat")
  split("rightbelow split", "input")
  vim.api.nvim_set_current_win(wins.queries)
  split("rightbelow split", "result")
  vim.api.nvim_set_current_win(wins.inv)
  split("rightbelow split", "schema")
  local cols, total = vim.o.columns, vim.o.lines - vim.o.cmdheight - 2
  vim.api.nvim_win_set_width(wins.inv, math.max(38, math.floor(cols * 0.28)))
  vim.api.nvim_win_set_width(wins.chat, math.max(40, math.floor(cols * 0.28)))
  vim.api.nvim_win_set_height(wins.inv, math.floor(total * 0.66))
  vim.api.nvim_win_set_height(wins.queries, math.max(6, math.floor(total * 0.28)))
  vim.api.nvim_win_set_height(wins.input, 3)
  win_opts(wins.inv, { cursorline = true })
  win_opts(wins.schema, {})
  win_opts(wins.queries, { cursorline = true, wrap = false })
  win_opts(wins.result, { wrap = false })
  win_opts(wins.chat, {})
  win_opts(wins.input, { fixh = true })
  vim.wo[wins.input].winbar = "%#DBDim# Enter send · Esc back · Tab next pane "
  M._keys()
  if #(data.queries or {}) > 0 then pcall(vim.api.nvim_win_set_cursor, wins.queries, { #data.queries, 0 }) end
  render()
  load_schema(false)
  vim.api.nvim_set_current_win(wins.inv)
  vim.api.nvim_create_autocmd("CursorMoved", { buffer = bufs.queries, callback = function()
    if alive(d) then render_result() end
  end })
  local saved = vim.o.laststatus
  vim.o.laststatus = 3
  local grp = vim.api.nvim_create_augroup("data_board", { clear = true })
  vim.api.nvim_create_autocmd("WinEnter", { group = grp, callback = function()
    if not alive(d) then return end
    local cw = vim.api.nvim_get_current_win()
    for name, win in pairs(d.wins) do
      if win == cw and d.changed[name] then d.changed[name] = nil; winbar(name, ""); render() end
    end
  end })
  vim.api.nvim_create_autocmd("TabLeave", { group = grp, callback = function()
    if alive(d) and vim.api.nvim_get_current_tabpage() == d.tab then vim.o.laststatus = saved end
  end })
  vim.api.nvim_create_autocmd("TabEnter", { group = grp, callback = function()
    if alive(d) and vim.api.nvim_get_current_tabpage() == d.tab then
      vim.o.laststatus = 3
      if stamp() ~= d.mtime then reload(true) end
    end
  end })
  vim.api.nvim_create_autocmd("TabClosed", { group = grp, callback = function()
    if not vim.api.nvim_tabpage_is_valid(d.tab) then
      vim.o.laststatus = saved
      d.closed = true
      if d.timer then pcall(function() d.timer:stop(); d.timer:close() end) end
      if D == d then D = nil end
    end
  end })
  local ticks = 0
  D.timer = vim.uv.new_timer()
  D.timer:start(120, 120, vim.schedule_wrap(function()
    if not alive(d) then return end
    ticks = ticks + 1
    local b = busy()
    if b then
      d.frame = d.frame % #SPIN + 1
      if d.spin_row and vim.api.nvim_buf_is_valid(d.bufs.chat) then
        vim.bo[d.bufs.chat].modifiable = true
        pcall(vim.api.nvim_buf_set_lines, d.bufs.chat, d.spin_row, d.spin_row + 1, false,
          { SPIN[d.frame] .. " the analyst is working… " .. elapsed(b.started) })
        vim.bo[d.bufs.chat].modifiable = false
      end
    end
    -- the analyst writes queries and investigation.md as it goes: show them live
    if ticks % 25 == 0 and (stamp() ~= d.mtime or (b and not d.job)) then reload(true) end
  end))
  if first then ask(first, "Investigate: " .. (nonil(data.meta.question) or data.title)) end
end

local function new_inv(connections)
  vim.ui.input({ prompt = "Data board · new investigation · the question to answer with the data: " }, function(question)
    if not question or vim.trim(question) == "" then return end
    vim.ui.input({ prompt = "Data board · a short title for it: ", default = question:sub(1, 48) }, function(title)
      if not title or vim.trim(title) == "" then return end
      local function create(conn)
        vim.ui.input({ prompt = "Database (empty: the connection's default): " }, function(db)
          if db == nil then return end
          local args = { python(), SCRIPT, "new", title, "--question", question, "--json" }
          if conn then vim.list_extend(args, { "--connection", conn }) end
          if vim.trim(db) ~= "" then vim.list_extend(args, { "--database", vim.trim(db) }) end
          local res = vim.system(args, { text = true }):wait()
          local ok, out = pcall(vim.json.decode, res.stdout or "")
          if res.code ~= 0 or not ok then return vim.notify("Data: " .. err_of(res), vim.log.levels.ERROR) end
          open_inv(out.dir, "Investigate this question: " .. question .. "\n\nStart from the schema and the knowledge "
            .. "file, check the data you'll rely on, write your first hypotheses into investigation.md, test them, "
            .. "and record findings with their [Qn]. Then tell me in a few lines where it stands.")
        end)
      end
      if #connections > 1 then
        local info = {}
        local res = vim.system({ python(), SCRIPT, "connections", "--details" }, { text = true }):wait()
        local okd, det = pcall(vim.json.decode, res.stdout or "")
        if okd and type(det) == "table" then for _, c in ipairs(det) do if type(c) == "table" then info[c.name] = c end end end
        vim.ui.select(connections, { prompt = "Data board · which ClickHouse connection should this investigation use?",
          format_item = function(c)
            local i = info[c]
            return i and string.format("%s  ·  %s@%s%s", c, i.user, i.url:gsub("^https?://", ""),
              i.database ~= "" and ("/" .. i.database) or "") or c
          end }, function(c) if c then create(c) end end)
      else
        create(connections[1])
      end
    end)
  end)
end

-- Ask for a ClickHouse connection, test it, and save it to ~/.config/data-board/connections.toml.
local function add_connection(after)
  vim.ui.input({ prompt = "Data board · ClickHouse connection name: ", default = "default" }, function(name)
    if not name or vim.trim(name) == "" then return end
    vim.ui.input({ prompt = "URL (http(s)://host:port, e.g. https://xyz.clickhouse.cloud:8443): " }, function(url)
      if not url or vim.trim(url) == "" then return end
      vim.ui.input({ prompt = "User: ", default = "default" }, function(user)
        if user == nil then return end
        local password = vim.fn.inputsecret("Password: ")
        vim.ui.input({ prompt = "Default database (empty: the user's): " }, function(db)
          if db == nil then return end
          local args = { python(), SCRIPT, "add-connection", vim.trim(name), "--url", vim.trim(url), "--user", vim.trim(user) }
          if vim.trim(db) ~= "" then vim.list_extend(args, { "--database", vim.trim(db) }) end
          local res = vim.system(args, { text = true, stdin = password }):wait()
          local ok, out = pcall(vim.json.decode, res.stdout or "")
          if res.code ~= 0 or not ok then return vim.notify("Data: " .. err_of(res), vim.log.levels.ERROR) end
          vim.notify(string.format("Connected to %s: ClickHouse %s as %s, database %s. Saved in %s.", out.name, out.version,
            out.user, out.database, vim.fn.fnamemodify(out.file, ":~")))
          if after then after() end
        end)
      end)
    end)
  end)
end

function M.open()
  set_hl()
  if D and alive(D) then return vim.api.nvim_set_current_tabpage(D.tab) end
  local res = vim.system({ python(), SCRIPT, "list" }, { text = true }):wait()
  local ok, found = pcall(vim.json.decode, res.stdout or "")
  if res.code ~= 0 or not ok then return vim.notify("Data: " .. err_of(res), vim.log.levels.ERROR) end
  if #found.connections == 0 then
    vim.notify("Data board: no ClickHouse connection yet. Let's add one (it's tested, then saved privately).")
    return add_connection(M.open)
  end
  local NEW = { new = true, title = "＋ New investigation…" }
  local CONN = { conn = true, title = "＋ Add a connection… (" .. table.concat(found.connections, ", ") .. ")" }
  local items = vim.list_extend(vim.list_extend({}, found.investigations), { NEW, CONN })
  local function label(x)
    if x.new or x.conn then return x.title end
    return string.format("%s  ·  %s  ·  %d queries, %d findings  ·  %s/%s  ·  %s", x.title, x.status or "exploring",
      x.queries, x.findings, x.connection or "default", x.database or "?", ago(x.mtime))
  end
  vim.ui.select(items, { prompt = "Data board · ClickHouse investigations (" .. vim.fn.fnamemodify(found.dir, ":~") .. ")" .. (#found.investigations == 0 and " · none yet" or ""), format_item = label },
    function(x)
      if not x then return end
      if x.conn then return add_connection(M.open) end
      if x.new then new_inv(found.connections) else open_inv(x.dir) end
    end)
end

return M
