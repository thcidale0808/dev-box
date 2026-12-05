-- Ticket board (Space ft): pick a plan from ~/notes/plans/ (written by the ticket-plan skill), then
-- browse its tickets: each one's content, dependency graph,
-- an agent's analysis and a chat with the agent about it. Backend: ~/.config/tickets/board.py.
--
--  ┌ tickets ┬ ticket ───────────┬ analysis ──────┐
--  │         ├ dependencies (graph) ──────────────┤
--  │         ├ chat ──────────────────────────────┤
--  │         │ ask ›                              │
--  └─────────┴────────────────────────────────────┘
--
-- The analysis (summary, work, complexity, risks, open questions) comes from Codex running
-- read-only in the main worktree. It starts by itself when you stay on an open ticket that has
-- none; `a` runs it again. The chat continues the analysis session, and running the analysis
-- again takes the chat's decisions into account. Both are kept in ~/notes/tickets/<repo>/.
--
--   Tab / S-Tab   next / previous pane            i      ask about the ticket (chat input)
--   a             analyse the ticket (again)      r      reload tickets
--   + / -         more / fewer upstream levels    w      whole plan graph / this ticket
--   Enter         list: open in PLAN.md · graph: select the ticket under the cursor
--   o             open in PLAN.md                 D / L  diff vs main / lazygit in its worktree
--   p             switch plan
--   q             close (in the input: Esc first)

local M = {}
local SCRIPT = vim.fn.expand("~/.config/tickets/board.py")
local ns = vim.api.nvim_create_namespace("ticket_board")
local SPIN = { "⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏" }
local LIST_W = 44
local B -- the open board

local STATE_HL = { done = "TBdone", review = "TBreview", progress = "TBprogress", ready = "TBready", blocked = "TBblocked" }
local STATE_LABEL = { done = "done", review = "in review", progress = "in progress", ready = "ready", blocked = "blocked" }

local function set_hl()
  local hl = vim.api.nvim_set_hl
  hl(0, "TBdone", { fg = "#9ece6a", bg = "#1f2d27" })
  hl(0, "TBreview", { fg = "#e0af68", bg = "#33291b" })
  hl(0, "TBprogress", { fg = "#7aa2f7", bg = "#1d2539" })
  hl(0, "TBready", { fg = "#c0caf5", bg = "#2a2f45" })
  hl(0, "TBblocked", { fg = "#737aa2", bg = "#1f2030" })
  hl(0, "TBfocus", { fg = "#1a1b26", bg = "#7aa2f7", bold = true })
  hl(0, "TBEdge", { fg = "#545c7e" })
  hl(0, "TBTitle", { fg = "#7aa2f7", bold = true })
  hl(0, "TBDim", { fg = "#565f89", italic = true })
  hl(0, "TBDone", { fg = "#565f89" })
  hl(0, "TBYou", { fg = "#7aa2f7", bold = true })
  hl(0, "TBAgent", { fg = "#73daca", bold = true })
  hl(0, "TBWarn", { fg = "#ff9e64" })
  hl(0, "TBErr", { fg = "#f7768e" })
  hl(0, "TBSizeS", { fg = "#1a1b26", bg = "#9ece6a", bold = true })
  hl(0, "TBSizeM", { fg = "#1a1b26", bg = "#7aa2f7", bold = true })
  hl(0, "TBSizeL", { fg = "#1a1b26", bg = "#e0af68", bold = true })
  hl(0, "TBSizeXL", { fg = "#1a1b26", bg = "#f7768e", bold = true })
  hl(0, "TBImp5", { fg = "#1a1b26", bg = "#f7768e", bold = true })
  hl(0, "TBImp4", { fg = "#1a1b26", bg = "#ff9e64", bold = true })
  hl(0, "TBImp3", { fg = "#1a1b26", bg = "#e0af68", bold = true })
  hl(0, "TBImp2", { fg = "#c0caf5", bg = "#3b4261" })
  hl(0, "TBImp1", { fg = "#737aa2", bg = "#292e42" })
  for state, group in pairs(STATE_HL) do
    local c = vim.api.nvim_get_hl(0, { name = group })
    hl(0, group .. "Icon", { fg = c.fg })
  end
end

local function esc(s) return (tostring(s):gsub("%%", "%%%%")) end

local function ago(ts)
  if not ts or ts == vim.NIL then return "" end
  local s = os.time() - math.floor(ts)
  if s < 90 then return "just now" end
  if s < 3600 then return math.floor(s / 60) .. " min ago" end
  if s < 86400 then return math.floor(s / 3600) .. " h ago" end
  return math.floor(s / 86400) .. " d ago"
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

local function mark(buf, row, col, end_col, group, prio)
  pcall(vim.api.nvim_buf_set_extmark, buf, ns, row, col, { end_col = end_col, hl_group = group, priority = prio or 200 })
end

local function line_hl(buf, row, group)
  pcall(vim.api.nvim_buf_set_extmark, buf, ns, row, 0, { end_row = row + 1, hl_group = group, hl_eol = false })
end

local function alive(b) return b and b == B and not b.closed and vim.api.nvim_tabpage_is_valid(b.tab) end

local function python() return vim.fn.exepath("python3") ~= "" and vim.fn.exepath("python3") or "python3" end

local function cur() return B.by_id[B.cur] end

-- ---------------------------------------------------------------------------
-- Panes
-- ---------------------------------------------------------------------------

local render -- all panes for the current ticket

local function render_list()
  local lines, marks = {}, {}
  for i, t in ipairs(B.data.tickets) do
    local title = t.title:gsub("`", "")
    local s = string.format(" %s %-4s %s", t.icon, t.id, title)
    if vim.fn.strdisplaywidth(s) > LIST_W - 4 then
      s = vim.fn.strcharpart(s, 0, LIST_W - 6) .. "…"
    end
    lines[i] = s
    marks[i] = t
  end
  put(B.bufs.list, lines)
  for i, t in ipairs(marks) do
    local row = i - 1
    local icon_end = 1 + #t.icon
    mark(B.bufs.list, row, 1, icon_end, STATE_HL[t.state] .. "Icon")
    mark(B.bufs.list, row, icon_end + 1, icon_end + 1 + #t.id, "TBTitle")
    if t.state == "done" then mark(B.bufs.list, row, icon_end + 1 + #t.id, #lines[i], "TBDone", 150) end
    local notes = t.notes or {}
    local a = notes.analysis
    local badge = {}
    if B.jobs[t.id] then
      table.insert(badge, { SPIN[B.frame] .. " ", "TBAgent" })
    elseif a and a ~= vim.NIL then
      table.insert(badge, { " " .. a.complexity .. " ", "TBSize" .. a.complexity })
    end
    if #badge > 0 then
      pcall(vim.api.nvim_buf_set_extmark, B.bufs.list, ns, row, 0, { virt_text = badge, virt_text_pos = "right_align" })
    end
  end
  local foot = { { { "" } } }
  local ready = {}
  for _, t in ipairs(B.data.tickets) do if t.state == "ready" then table.insert(ready, t.id) end end
  if #ready > 0 then
    table.insert(foot, { { " Ready to start  ", "TBDim" }, { table.concat(ready, ", "), "TBreadyIcon" } })
  end
  if B.data.chain and #B.data.chain > 0 then
    table.insert(foot, { { " Longest open chain", "TBDim" } })
    table.insert(foot, { { " " .. table.concat(B.data.chain, " → "), "TBTitle" } })
  end
  local jobs = 0
  for _ in pairs(B.jobs) do jobs = jobs + 1 end
  if jobs > 0 then
    table.insert(foot, { { "" } })
    table.insert(foot, { { " " .. SPIN[B.frame] .. " codex is working on " .. jobs .. (jobs == 1 and " ticket" or " tickets"), "TBAgent" } })
  end
  pcall(vim.api.nvim_buf_set_extmark, B.bufs.list, ns, #lines - 1, 0, { virt_lines = foot })
end

local function render_ticket(t)
  local lines = { "# " .. t.id .. " — " .. t.title, "", "> " .. t.icon .. " " .. t.summary, "" }
  vim.list_extend(lines, t.body)
  put(B.bufs.ticket, lines)
  local room = vim.api.nvim_win_get_width(B.wins.ticket) - #t.id - 14
  local title = t.title:gsub("`", "")
  if vim.fn.strchars(title) > room then title = vim.fn.strcharpart(title, 0, room - 1) .. "…" end
  vim.wo[B.wins.ticket].winbar = " %#TBTitle#" .. esc(t.id) .. "%* · " .. esc(title) .. "%=%#TBDim#o plan "
end

local function render_analysis(t)
  local buf, lines, hls = B.bufs.analysis, {}, {}
  local notes, job = t.notes or {}, B.jobs[t.id]
  local a = notes.analysis ~= vim.NIL and notes.analysis or nil
  local function add(s, group) table.insert(lines, s); if group then hls[#lines - 1] = group end end
  B.spin.analysis = nil
  if job and job.kind == "analyze" then
    add("")
    B.spin.analysis = { row = #lines, text = " codex is reading the ticket and the code…", started = job.started }
    add("")
    add("")
    add("It takes a minute or two. You can keep browsing; it carries on in the background.", "TBDim")
  end
  if B.errors[t.id] then
    add("⚠ " .. B.errors[t.id], "TBErr")
    add("")
  end
  if a and not job then
    if notes.outdated then
      add("⚠ Made before refinement questions existed. Refreshing it" .. (t.state == "done" and " needs a." or "…"), "TBWarn")
      add("")
    elseif notes.stale then
      add("⚠ The ticket changed since this analysis. Press a to refresh it.", "TBWarn")
      add("")
    end
    add("**" .. a.summary .. "**")
    add("")
    add("`" .. a.complexity .. "` " .. a.complexity_why)
    hls.size = #lines - 1
    add("")
    add("## Work")
    for _, w in ipairs(a.work) do add("- " .. w) end
    if #a.risks > 0 then
      add("")
      add("## Risks")
      for _, r in ipairs(a.risks) do add("- " .. r) end
    end
    add("")
    add("## Refinement questions")
    if #a.questions == 0 then
      add("None: the ticket and the plan answer everything codex looked for.", "TBDim")
    else
      for _, q in ipairs(a.questions) do
        if type(q) == "table" then
          add("`" .. q.importance .. "` " .. q.question)
          hls.imp = hls.imp or {}
          table.insert(hls.imp, { #lines - 1, q.importance })
        else
          add("- " .. q)
        end
      end
      add("")
      add("Importance 5 blocks the work, 1 is nice to know. Answer in the chat, then press a to update.", "TBDim")
    end
  elseif not job then
    add("")
    if t.state == "done" then
      add("No analysis: this ticket is done. Press a to analyse it anyway.", "TBDim")
    else
      add("No analysis yet. It starts by itself if you stay on this ticket, or press a.", "TBDim")
    end
  end
  put(buf, lines)
  for row, group in pairs(hls) do
    if type(row) == "number" then line_hl(buf, row, group) end
  end
  for _, imp in ipairs(hls.imp or {}) do
    mark(buf, imp[1], 0, 3, "TBImp" .. imp[2], 250)
  end
  if hls.size and a then
    mark(buf, hls.size, 0, #a.complexity + 2, "TBSize" .. a.complexity, 250)
  end
  local right = a and ("codex · " .. ago(notes.ts) .. " · a refresh") or "a analyse"
  vim.wo[B.wins.analysis].winbar = " %#TBAgent#✦ Analysis%*%=%#TBDim#" .. esc(right) .. " "
end

local function graph_data(t)
  if B.whole then return B.data.all end
  return B.dags[t.id] or t.dag
end

local function render_graph(t)
  local buf, dag = B.bufs.graph, graph_data(t)
  local lines = vim.deepcopy(dag.lines)
  put(buf, lines)
  for row = 0, #lines - 1 do line_hl(buf, row, "TBEdge") end
  local focus
  for _, nd in ipairs(dag.nodes) do
    local group = (nd.id == t.id) and "TBfocus" or STATE_HL[nd.state]
    mark(buf, nd.row, nd.bcol, nd.bcol + nd.blen, group, 300)
    if nd.id == t.id then focus = nd end
  end
  local left = B.whole and " %#TBTitle#Whole plan%*" or (" %#TBTitle#Dependencies%* · needs ← %#TBTitle#" .. esc(t.id) .. "%* → unblocks")
  local hints = {}
  if not B.whole then
    if dag.hidden_up then table.insert(hints, "+ more upstream") end
    if (B.up[t.id] or 1) > 1 then table.insert(hints, "- fewer") end
  end
  table.insert(hints, B.whole and "w this ticket" or "w whole plan")
  table.insert(hints, "Enter select")
  vim.wo[B.wins.graph].winbar = left .. "%=%#TBDim#" .. esc(table.concat(hints, " · ")) .. " "
  if focus and vim.api.nvim_get_current_win() ~= B.wins.graph then
    pcall(vim.api.nvim_win_set_cursor, B.wins.graph, { focus.row + 1, focus.bcol })
    vim.api.nvim_win_call(B.wins.graph, function() vim.cmd("normal! zz") end)
  end
end

local function render_chat(t)
  local buf, lines, hls = B.bufs.chat, {}, {}
  local notes, job = t.notes or {}, B.jobs[t.id]
  local function add(s, group) table.insert(lines, s); if group then table.insert(hls, { #lines - 1, group }) end end
  local function you(q)
    for i, l in ipairs(vim.split(q, "\n", { plain = true })) do
      add((i == 1 and "you › " or "      ") .. l)
      if i == 1 then table.insert(hls, { #lines - 1, "TBYou", 5 }) end
    end
  end
  B.spin.chat = nil
  local chat = notes.chat or {}
  if #chat == 0 and not (job and job.kind == "ask") and #(B.queue[t.id] or {}) == 0 then
    add("")
    add("Ask codex about " .. t.id .. ": the approach, an open question, the code involved.", "TBDim")
    add("It continues the analysis session, so it already knows the ticket. Press i to type.", "TBDim")
  end
  for _, e in ipairs(chat) do
    you(e.q)
    add("codex ›")
    table.insert(hls, { #lines - 1, "TBAgent", 7 })
    vim.list_extend(lines, vim.split(e.a, "\n", { plain = true }))
    add("")
  end
  if job and job.kind == "ask" then
    you(job.q)
    B.spin.chat = { row = #lines, text = " codex is thinking…", started = job.started }
    add("")
  end
  for _, q in ipairs(B.queue[t.id] or {}) do
    you(q)
    add("  (waiting for the analysis to finish)", "TBDim")
  end
  if B.chat_errors[t.id] then add("⚠ " .. B.chat_errors[t.id], "TBErr") end
  put(buf, lines)
  for _, h in ipairs(hls) do
    if h[3] then mark(buf, h[1], 0, h[3], h[2], 250) else line_hl(buf, h[1], h[2]) end
  end
  local n = #chat
  vim.wo[B.wins.chat].winbar = " %#TBAgent#Chat%* · " .. esc(t.id) .. " · " .. n .. (n == 1 and " message" or " messages")
    .. "%=%#TBDim#i ask · Tab next pane · q close "
  if vim.api.nvim_get_current_win() ~= B.wins.chat then
    pcall(vim.api.nvim_win_set_cursor, B.wins.chat, { math.max(1, #lines), 0 })
  end
end

local function render_spinners()
  for pane, sp in pairs(B.spin) do
    local buf = B.bufs[pane]
    if sp and vim.api.nvim_buf_is_valid(buf) and sp.row < vim.api.nvim_buf_line_count(buf) then
      local text = SPIN[B.frame] .. sp.text .. " " .. (os.time() - sp.started) .. "s"
      vim.bo[buf].modifiable = true
      vim.api.nvim_buf_set_lines(buf, sp.row, sp.row + 1, false, { text })
      vim.bo[buf].modifiable = false
      line_hl(buf, sp.row, "TBAgent")
    end
  end
end

render = function()
  local t = cur()
  if not t then return end
  render_ticket(t)
  render_analysis(t)
  render_graph(t)
  render_chat(t)
end

-- ---------------------------------------------------------------------------
-- Agent jobs
-- ---------------------------------------------------------------------------

local analyze, ask_now

local function tick()
  if not alive(B) then return end
  B.frame = B.frame % #SPIN + 1
  render_spinners()
  if next(B.jobs) then render_list() end
end

local function job_done(b, id)
  b.jobs[id] = nil
  if not alive(b) then return end
  render_list()
  if b.cur == id then render() end
  local q = b.queue[id]
  if q and #q > 0 then ask_now(id, table.remove(q, 1)) end
end

analyze = function(id, auto)
  local b, t = B, B.by_id[id]
  if b.jobs[id] then
    if not auto then vim.notify("codex is already working on " .. id) end
    return
  end
  b.jobs[id] = { kind = "analyze", started = os.time() }
  b.errors[id] = nil
  render_list()
  if b.cur == id then render() end
  vim.system({ python(), SCRIPT, "analyze", id, "--plan", b.plan }, { text = true, cwd = b.cwd }, function(res)
    vim.schedule(function()
      if res.code == 0 then
        local ok, data = pcall(vim.json.decode, res.stdout)
        if ok then t.notes = data else b.errors[id] = "couldn't read the analysis" end
      else
        b.errors[id] = vim.trim(res.stderr ~= "" and res.stderr or res.stdout)
      end
      job_done(b, id)
      if alive(b) and b.cur ~= id then vim.notify("Analysis of " .. id .. " is ready.") end
    end)
  end)
end

ask_now = function(id, text)
  local b, t = B, B.by_id[id]
  b.jobs[id] = { kind = "ask", q = text, started = os.time() }
  b.chat_errors[id] = nil
  if b.cur == id then render_chat(t) end
  render_list()
  vim.system({ python(), SCRIPT, "ask", id, "--plan", b.plan }, { text = true, cwd = b.cwd, stdin = text }, function(res)
    vim.schedule(function()
      t.notes = t.notes or {}
      t.notes.chat = t.notes.chat or {}
      if res.code == 0 then
        table.insert(t.notes.chat, { q = text, a = vim.trim(res.stdout), ts = os.time() })
      else
        b.chat_errors[id] = vim.trim(res.stderr ~= "" and res.stderr or res.stdout)
      end
      job_done(b, id)
      if alive(b) and b.cur ~= id and res.code == 0 then vim.notify("codex answered on " .. id .. ".") end
    end)
  end)
end

local function ask(text)
  text = vim.trim(text or "")
  if text == "" then return end
  local id = B.cur
  if B.jobs[id] then -- one codex session per ticket: wait for the running turn
    B.queue[id] = B.queue[id] or {}
    table.insert(B.queue[id], text)
    render_chat(cur())
  else
    ask_now(id, text)
  end
end

-- Start the analysis by itself after a short stay on an open ticket that has none.
local function schedule_auto(id)
  if B.dwell then B.dwell:stop() end
  local t = B.by_id[id]
  local a = t.notes and t.notes.analysis
  local outdated = t.notes and t.notes.outdated
  if t.state == "done" or (a and a ~= vim.NIL and not outdated) or B.jobs[id] or B.errors[id] then return end
  local b = B
  b.dwell = vim.defer_fn(function()
    if alive(b) and b.cur == id and not b.jobs[id] then analyze(id, true) end
  end, 1500)
end

-- ---------------------------------------------------------------------------
-- Selection, graph levels, reload
-- ---------------------------------------------------------------------------

local function select(id, move_list)
  if not B.by_id[id] then return end
  B.cur = id
  if move_list then
    for i, t in ipairs(B.data.tickets) do
      if t.id == id then pcall(vim.api.nvim_win_set_cursor, B.wins.list, { i, 0 }) end
    end
  end
  render()
  schedule_auto(id)
end

local function graph_width() return math.max(60, vim.api.nvim_win_get_width(B.wins.graph) - 2) end

local function set_levels(delta)
  if B.whole then return end
  local id = B.cur
  local up = math.max(1, (B.up[id] or 1) + delta)
  if up == (B.up[id] or 1) then return end
  local dag = B.dags[id] or B.by_id[id].dag
  if delta > 0 and not dag.hidden_up then
    vim.notify("Nothing more upstream of " .. id .. ".")
    return
  end
  B.up[id] = up
  local res = vim.system({ python(), SCRIPT, "dag", id, "--plan", B.plan, "--up", tostring(up), "--width", tostring(graph_width()) },
    { text = true, cwd = B.cwd }):wait()
  if res.code == 0 then
    B.dags[id] = vim.json.decode(res.stdout)
    render_graph(cur())
  end
end

local function load(plan, width)
  local res = vim.system({ python(), SCRIPT, "data", "--plan", plan, "--width", tostring(width) }, { text = true }):wait()
  if res.code ~= 0 then
    vim.notify("tickets: " .. vim.trim(res.stderr ~= "" and res.stderr or res.stdout), vim.log.levels.ERROR)
    return nil
  end
  local ok, data = pcall(vim.json.decode, res.stdout)
  if not ok then
    vim.notify("tickets: couldn't read the ticket data", vim.log.levels.ERROR)
    return nil
  end
  return data
end

local function set_data(data)
  B.data = data
  B.by_id = {}
  for _, t in ipairs(data.tickets) do B.by_id[t.id] = t end
  B.dags = {}
end

local function reload()
  local keep = {}
  for id, t in pairs(B.by_id) do keep[id] = t.notes end
  local data = load(B.plan, graph_width())
  if not data then return end
  set_data(data)
  for id, t in pairs(B.by_id) do -- answers that arrived while loading are in the store anyway
    if B.jobs[id] and keep[id] then t.notes = keep[id] end
  end
  render_list()
  select(B.by_id[B.cur] and B.cur or data.tickets[1].id, true)
end

-- ---------------------------------------------------------------------------
-- Layout and keys
-- ---------------------------------------------------------------------------

local function open_in_plan(t)
  if not B.data.plan or B.data.plan == vim.NIL then return end
  local path = B.data.plan.path
  vim.cmd("tabclose")
  vim.cmd("edit " .. vim.fn.fnameescape(path))
  vim.api.nvim_win_set_cursor(0, { t.line, 0 })
  vim.cmd("normal! zt")
end

local function close()
  if B then B.closed = true end
  if B and B.timer then B.timer:stop(); B.timer:close() end
  if B and vim.api.nvim_tabpage_is_valid(B.tab) then
    if #vim.api.nvim_list_tabpages() > 1 then
      vim.cmd("tabclose")
    else
      vim.cmd("enew")
    end
  end
  B = nil
end

local ORDER = { "list", "ticket", "analysis", "graph", "chat", "input" }

local function cycle(dir)
  local w = vim.api.nvim_get_current_win()
  local i = 1
  for k, name in ipairs(ORDER) do if B.wins[name] == w then i = k end end
  local name = ORDER[(i - 1 + dir) % #ORDER + 1]
  vim.cmd("stopinsert")
  vim.api.nvim_set_current_win(B.wins[name])
  if name == "input" then vim.cmd("startinsert!") end
end

local function focus_input()
  vim.api.nvim_set_current_win(B.wins.input)
  vim.cmd("startinsert!")
end

local function node_under_cursor()
  local dag = graph_data(cur())
  local row, col = unpack(vim.api.nvim_win_get_cursor(B.wins.graph))
  local best, dist
  for _, nd in ipairs(dag.nodes) do
    if nd.row == row - 1 then
      local d = (col < nd.bcol and nd.bcol - col) or (col >= nd.bcol + nd.blen and col - nd.bcol - nd.blen + 1) or 0
      if not dist or d < dist then best, dist = nd, d end
    end
  end
  return best
end

local function keys()
  local function map(bufs, lhs, fn, mode)
    for _, name in ipairs(bufs) do
      vim.keymap.set(mode or "n", lhs, fn, { buffer = B.bufs[name], nowait = true, silent = true })
    end
  end
  local panes = { "list", "ticket", "analysis", "graph", "chat" }
  map(panes, "q", close)
  map(panes, "<Tab>", function() cycle(1) end)
  map(panes, "<S-Tab>", function() cycle(-1) end)
  map(panes, "i", focus_input)
  map(panes, "a", function() analyze(B.cur) end)
  map(panes, "r", reload)
  map(panes, "+", function() set_levels(1) end)
  map(panes, "-", function() set_levels(-1) end)
  map(panes, "w", function() B.whole = not B.whole; render_graph(cur()) end)
  map(panes, "o", function() open_in_plan(cur()) end)
  map(panes, "p", function() close(); M.open() end)
  map(panes, "D", function()
    local t = cur()
    if t.branch == vim.NIL or not t.branch then return vim.notify(t.id .. " has no branch yet") end
    close()
    vim.cmd("DiffviewOpen main..." .. t.branch)
  end)
  map(panes, "L", function()
    local t = cur()
    if t.worktree == vim.NIL or not t.worktree then return vim.notify(t.id .. " has no worktree yet") end
    local prev = vim.fn.getcwd()
    vim.cmd("cd " .. vim.fn.fnameescape(t.worktree))
    vim.cmd("LazyGit")
    vim.cmd("cd " .. vim.fn.fnameescape(prev))
  end)
  map({ "list" }, "<CR>", function() open_in_plan(cur()) end)
  map({ "graph" }, "<CR>", function()
    local nd = node_under_cursor()
    if nd then
      if B.whole then B.whole = false end
      select(nd.id, true)
    end
  end)
  map({ "input" }, "<Tab>", function() cycle(1) end, { "n", "i" })
  map({ "input" }, "<S-Tab>", function() cycle(-1) end, { "n", "i" })
  map({ "input" }, "<Esc>", function()
    vim.cmd("stopinsert")
    vim.api.nvim_set_current_win(B.wins.list)
  end, { "n", "i" })
  map({ "input" }, "q", close)
end

local function win_opts(win, o)
  local wo = vim.wo[win]
  wo.number, wo.relativenumber, wo.signcolumn, wo.foldcolumn = false, false, "no", "0"
  wo.cursorline, wo.wrap, wo.linebreak, wo.spell, wo.list = o.cursorline or false, o.wrap or false, true, false, false
  wo.conceallevel = 2
  wo.winfixwidth, wo.winfixheight = o.fixw or false, o.fixh or false
  wo.statusline = " "
end

local open_plan

-- Pick a plan from the plans folder, then open the board on it.
function M.open()
  set_hl()
  if B and alive(B) then
    vim.api.nvim_set_current_tabpage(B.tab)
    return
  end
  local res = vim.system({ python(), SCRIPT, "plans" }, { text = true }):wait()
  local ok, found = pcall(vim.json.decode, res.stdout or "")
  if res.code ~= 0 or not ok then
    vim.notify("tickets: " .. vim.trim(res.stderr or ""), vim.log.levels.ERROR)
    return
  end
  local dir = vim.fn.fnamemodify(found.dir, ":~")
  if #found.plans == 0 then
    vim.notify("No plan found in " .. dir .. ".\nCreate one with the ticket-plan skill (ask Claude Code or Codex to plan the work).",
      vim.log.levels.WARN)
    return
  end
  local function label(p)
    local code = (p.repo and p.repo ~= vim.NIL) and vim.fn.fnamemodify(p.repo, ":~") or "no code"
    return string.format("%s  ·  %d/%d done  ·  %s  ·  %s", p.title, p.done, p.tickets, code, ago(p.mtime))
  end
  local has_telescope = pcall(require, "telescope")
  if not has_telescope then
    vim.ui.select(found.plans, { prompt = "Plan (" .. dir .. ")", format_item = label }, function(p)
      if p then open_plan(p.path) end
    end)
    return
  end
  local pickers, finders = require("telescope.pickers"), require("telescope.finders")
  local conf, actions = require("telescope.config").values, require("telescope.actions")
  local action_state = require("telescope.actions.state")
  pickers.new({}, {
    prompt_title = "Plans (" .. dir .. ")",
    finder = finders.new_table({
      results = found.plans,
      entry_maker = function(p)
        return { value = p, display = label(p), ordinal = p.title .. " " .. p.name, path = p.path }
      end,
    }),
    sorter = conf.generic_sorter({}),
    previewer = conf.file_previewer({}),
    attach_mappings = function(bufnr)
      actions.select_default:replace(function()
        local entry = action_state.get_selected_entry()
        actions.close(bufnr)
        if entry then vim.schedule(function() open_plan(entry.value.path) end) end
      end)
      return true
    end,
  }):find()
end

open_plan = function(plan)
  local width_guess = math.max(60, vim.o.columns - LIST_W - 3)
  local data = load(plan, width_guess)
  if not data then return end

  vim.cmd("tabnew")
  B = { tab = vim.api.nvim_get_current_tabpage(), cwd = vim.fn.getcwd(), plan = plan, bufs = {}, wins = {}, jobs = {},
        queue = {}, errors = {}, chat_errors = {}, up = {}, dags = {}, spin = {}, frame = 1, whole = false }
  set_data(data)
  local b = B
  local wins, bufs = B.wins, B.bufs
  bufs.list = scratch("tickets://list")
  bufs.ticket = scratch("tickets://ticket", "markdown")
  bufs.analysis = scratch("tickets://analysis", "markdown")
  bufs.graph = scratch("tickets://graph")
  bufs.chat = scratch("tickets://chat", "markdown")
  bufs.input = vim.api.nvim_create_buf(false, true)
  vim.bo[bufs.input].bufhidden = "wipe"
  vim.bo[bufs.input].buftype = "prompt"
  pcall(vim.api.nvim_buf_set_name, bufs.input, "tickets://ask")

  local empty = vim.api.nvim_get_current_buf()
  wins.list = vim.api.nvim_get_current_win()
  vim.api.nvim_win_set_buf(wins.list, bufs.list)
  pcall(vim.api.nvim_buf_delete, empty, { force = true })
  vim.cmd("rightbelow vsplit")
  wins.ticket = vim.api.nvim_get_current_win()
  vim.api.nvim_win_set_buf(wins.ticket, bufs.ticket)
  vim.cmd("rightbelow split")
  wins.graph = vim.api.nvim_get_current_win()
  vim.api.nvim_win_set_buf(wins.graph, bufs.graph)
  vim.cmd("rightbelow split")
  wins.chat = vim.api.nvim_get_current_win()
  vim.api.nvim_win_set_buf(wins.chat, bufs.chat)
  vim.cmd("rightbelow split")
  wins.input = vim.api.nvim_get_current_win()
  vim.api.nvim_win_set_buf(wins.input, bufs.input)
  vim.api.nvim_set_current_win(wins.ticket)
  vim.cmd("rightbelow vsplit")
  wins.analysis = vim.api.nvim_get_current_win()
  vim.api.nvim_win_set_buf(wins.analysis, bufs.analysis)

  local total = vim.o.lines - vim.o.cmdheight - 1
  vim.api.nvim_win_set_width(wins.list, LIST_W)
  vim.api.nvim_win_set_height(wins.input, 2)
  local top = math.floor(total * 0.42)
  vim.api.nvim_win_set_height(wins.ticket, top)
  local maxg = 0
  for _, t in ipairs(data.tickets) do maxg = math.max(maxg, #t.dag.lines) end
  vim.api.nvim_win_set_height(wins.graph, math.min(math.max(maxg + 1, 6), math.floor(total * 0.25)))
  vim.api.nvim_win_set_width(wins.ticket, math.floor((vim.o.columns - LIST_W) * 0.55))

  win_opts(wins.list, { cursorline = true, fixw = true })
  win_opts(wins.ticket, { wrap = true })
  win_opts(wins.analysis, { wrap = true })
  win_opts(wins.graph, { fixh = true })
  win_opts(wins.chat, { wrap = true })
  win_opts(wins.input, { wrap = true, fixh = true })
  vim.fn.prompt_setprompt(bufs.input, "ask › ")
  vim.fn.prompt_setcallback(bufs.input, function(text) ask(text) end)
  pcall(vim.api.nvim_buf_set_extmark, bufs.input, ns, 0, 0, {})
  vim.wo[wins.input].winbar = "%#TBDim# Enter send · Tab next pane · Esc back to the list "

  local open = 0
  for _, t in ipairs(data.tickets) do if t.state ~= "done" then open = open + 1 end end
  vim.wo[wins.list].winbar = " %#TBTitle#" .. esc(data.plan.title) .. "%*%=%#TBDim#" .. open .. "/" .. #data.tickets .. " open "

  -- the graph was drawn for a guessed width; redraw now the pane exists if it's narrower
  if graph_width() < width_guess - 4 then
    local again = load(B.plan, graph_width())
    if again then set_data(again) end
  end
  keys()
  render_list()

  local start
  for _, state in ipairs({ "review", "progress", "ready" }) do
    for _, t in ipairs(data.tickets) do
      if not start and t.state == state then start = t.id end
    end
  end
  vim.api.nvim_set_current_win(wins.list)
  select(start or data.tickets[1].id, true)

  vim.api.nvim_create_autocmd("CursorMoved", {
    buffer = bufs.list,
    callback = function()
      if not alive(b) then return end
      local t = b.data.tickets[vim.api.nvim_win_get_cursor(b.wins.list)[1]]
      if t and t.id ~= b.cur then select(t.id) end
    end,
  })
  vim.api.nvim_create_autocmd("TabClosed", {
    callback = function()
      if b and not vim.api.nvim_tabpage_is_valid(b.tab) then
        b.closed = true
        if b.timer then pcall(function() b.timer:stop(); b.timer:close() end) end
        if B == b then B = nil end
      end
    end,
  })
  local saved = vim.o.laststatus
  vim.o.laststatus = 3
  local grp = vim.api.nvim_create_augroup("ticket_board_status", { clear = true })
  vim.api.nvim_create_autocmd("TabLeave", { group = grp, callback = function()
    if alive(b) and vim.api.nvim_get_current_tabpage() == b.tab then vim.o.laststatus = saved end
  end })
  vim.api.nvim_create_autocmd("TabEnter", { group = grp, callback = function()
    if alive(b) and vim.api.nvim_get_current_tabpage() == b.tab then vim.o.laststatus = 3 end
  end })
  vim.api.nvim_create_autocmd("TabClosed", { group = grp, callback = function()
    if not vim.api.nvim_tabpage_is_valid(b.tab) then vim.o.laststatus = saved end
  end })
  B.timer = vim.uv.new_timer()
  B.timer:start(120, 120, vim.schedule_wrap(function()
    if alive(b) and next(b.jobs) then tick() end
  end))
end

return M
