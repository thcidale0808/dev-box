-- Ticket board (Space ft): pick a plan from ~/notes/plans/ (written by the ticket-plan skill), then
-- work through its tickets with two kinds of agents. Backend: ~/.config/tickets/board.py.
--
--  ┌ tickets ┬ ticket ──────────┬ analysis ──────┬ Coordinator ────┐
--  │         ├ dependencies (graph) ─────────────┤ (Claude Code)   │
--  │         ├ task agent · T8 (Codex) ──────────┤ always visible  │
--  │         │ task ›                            │ you ›           │
--  └─────────┴───────────────────────────────────┴─────────────────┘
--
-- Coordinator: one Claude Code session per plan. It knows the plan, records decisions in it,
-- briefs task agents and unblocks them; it never implements (it can only edit the plan).
-- Task agent: one Codex per ticket, in the ticket's worktree and its own herdr tab, responsible
-- for implementing it. `s` starts it: the Coordinator writes the briefing, then the board creates
-- the worktree, starts Codex and sends it the briefing. Its chat shows while the ticket has one.
-- Agents talk through the board: a task agent's `@coordinator: …` line goes to the Coordinator,
-- and the Coordinator's `→ T8: …` lines go to that task agent (at most two hops, so they can't loop).
-- Approval prompts (a commit, a command outside the sandbox) go to the Coordinator, which checks
-- the work and approves or denies; it asks you only for what's your call (anything touching main).
--
-- The analysis (summary, work, complexity, risks, refinement questions) is a read-only Codex run.
--
--   Tab / S-Tab   next / previous pane            c      message the Coordinator
--   s             start the task agent (or show its herdr tab)          i  message the task agent
--   b             ask the Coordinator for a (new) briefing              a  analyse the ticket (again)
--   f             refine: the Coordinator asks the ticket's open questions one at a time and notes the answers
--   + / -         more / fewer upstream levels    w      whole plan graph / this ticket
--   Enter         list: open in the plan · graph: select the ticket under the cursor
--   o             open in the plan                D / L  diff vs main / lazygit in its worktree
--   r             reload                          p      switch plan
--   C             hand the Coordinator over to a fresh session (it catches up from a handoff note)
--   K             the ticket's key learnings (technical and business): open them, or have the Coordinator
--                 write them (also happens by itself when a board-run ticket becomes done)
--   R             run a retro: the Coordinator asks the task agents, then writes retro-<date>.md
--   q             close (in an input: Esc first)

local M = {}
local SCRIPT = vim.fn.expand("~/.config/tickets/board.py")
local ns = vim.api.nvim_create_namespace("ticket_board")
local SPIN = { "⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏" }
local LIST_W = 40
local MAX_HOPS = 2 -- agent-to-agent forwarding depth
local B -- the open board

local STATE_HL = { done = "TBdone", review = "TBreview", progress = "TBprogress", ready = "TBready", blocked = "TBblocked" }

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
  hl(0, "TBCoord", { fg = "#bb9af7", bold = true })
  hl(0, "TBBrief", { fg = "#e0af68", bold = true })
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
  for _, group in pairs(STATE_HL) do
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

local function elapsed(started)
  local s = os.time() - started
  return s < 60 and (s .. "s") or (math.floor(s / 60) .. "m" .. string.format("%02d", s % 60) .. "s")
end

local function scratch(name, ft, keep)
  local buf = vim.api.nvim_create_buf(false, true)
  vim.bo[buf].bufhidden = keep and "hide" or "wipe"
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

local function valid(win) return win and vim.api.nvim_win_is_valid(win) end
local function alive(b) return b and b == B and not b.closed and vim.api.nvim_tabpage_is_valid(b.tab) end
local function python() return vim.fn.exepath("python3") ~= "" and vim.fn.exepath("python3") or "python3" end
local function cur() return B.by_id[B.cur] end
local function nonil(v) if v == vim.NIL then return nil end return v end
local function err_of(res) return vim.trim((res.stderr ~= "" and res.stderr) or res.stdout or "failed") end

local function backend(args, opts, cb)
  local cmd = { python(), SCRIPT }
  vim.list_extend(cmd, args)
  vim.list_extend(cmd, { "--plan", B.plan })
  return vim.system(cmd, vim.tbl_extend("force", { text = true, cwd = B.cwd }, opts or {}), cb and function(res)
    vim.schedule(function() cb(res) end)
  end or nil)
end

-- ---------------------------------------------------------------------------
-- Panes
-- ---------------------------------------------------------------------------

local render, render_task, render_coord, render_list, layout_task

local function ticket_busy(id)
  return B.jobs["a:" .. id] or B.jobs["t:" .. id] or B.jobs["s:" .. id] or B.jobs["ap:" .. id] or B.jobs["k:" .. id]
end

local LEARNED = "\u{f0eb}" -- a lightbulb (Nerd Font): the ticket has key learnings

local function list_badge(t)
  local a, badge = nonil((t.notes or {}).analysis), {}
  if nonil((t.notes or {}).learnings_path) then table.insert(badge, { LEARNED .. " ", "TBBrief" }) end
  if t.task_agent then
    local st = t.task_agent.status
    table.insert(badge, { st == "working" and (SPIN[B.frame] .. " ") or (st == "blocked" and "! " or "⚙ "),
      st == "blocked" and "TBWarn" or "TBAgent" })
  elseif ticket_busy(t.id) then
    table.insert(badge, { SPIN[B.frame] .. " ", "TBAgent" })
  end
  if a then table.insert(badge, { " " .. a.complexity .. " ", "TBSize" .. a.complexity }) end
  return badge
end

render_list = function()
  local lines, badges = {}, {}
  for i, t in ipairs(B.data.tickets) do
    badges[i] = list_badge(t)
    local room = 0 -- the badges' width on the right, at least 5 so titles line up
    for _, b in ipairs(badges[i]) do room = room + vim.fn.strdisplaywidth(b[1]) end
    room = math.max(room, 5)
    local s = string.format(" %s %-4s %s", t.icon, t.id, (t.title:gsub("`", "")))
    if vim.fn.strdisplaywidth(s) > LIST_W - room then s = vim.fn.strcharpart(s, 0, LIST_W - room - 2) .. "…" end
    lines[i] = s
  end
  put(B.bufs.list, lines)
  for i, t in ipairs(B.data.tickets) do
    local row, icon_end, badge = i - 1, 1 + #t.icon, badges[i]
    mark(B.bufs.list, row, 1, icon_end, STATE_HL[t.state] .. "Icon")
    mark(B.bufs.list, row, icon_end + 1, icon_end + 1 + #t.id, "TBTitle")
    if t.state == "done" then mark(B.bufs.list, row, icon_end + 1 + #t.id, #lines[i], "TBDone", 150) end
    if #badge > 0 then
      pcall(vim.api.nvim_buf_set_extmark, B.bufs.list, ns, row, 0, { virt_text = badge, virt_text_pos = "right_align" })
    end
  end
  local foot, ready, agents = { { { "" } } }, {}, {}
  for _, t in ipairs(B.data.tickets) do
    if t.state == "ready" then table.insert(ready, t.id) end
    if t.task_agent then table.insert(agents, t.id .. (t.task_agent.status == "blocked" and "!" or "")) end
  end
  if #ready > 0 then table.insert(foot, { { " Ready to start  ", "TBDim" }, { table.concat(ready, ", "), "TBreadyIcon" } }) end
  if #agents > 0 then table.insert(foot, { { " Task agents     ", "TBDim" }, { table.concat(agents, ", "), "TBAgent" } }) end
  if B.data.chain and #B.data.chain > 0 then
    table.insert(foot, { { " Longest open chain", "TBDim" } })
    table.insert(foot, { { " " .. table.concat(B.data.chain, " → "), "TBTitle" } })
  end
  table.insert(foot, { { "" } })
  table.insert(foot, { { " ⚙ agent  ! needs you  M size  " .. LEARNED .. " learned", "TBDim" } })
  pcall(vim.api.nvim_buf_set_extmark, B.bufs.list, ns, #lines - 1, 0, { virt_lines = foot })
end

local function render_ticket(t)
  local lines = { "# " .. t.id .. " — " .. t.title, "", "> " .. t.icon .. " " .. t.summary, "" }
  vim.list_extend(lines, t.body)
  put(B.bufs.ticket, lines)
  local learned = t.notes and nonil(t.notes.learnings_path)
  local hint = ((t.task_agent or t.state == "done") and "o plan" or "s start agent · o plan") .. (learned and " · K learnings" or "")
  local room = vim.api.nvim_win_get_width(B.wins.ticket) - #t.id - #hint - 8
  local title = t.title:gsub("`", "")
  if vim.fn.strchars(title) > room then title = vim.fn.strcharpart(title, 0, math.max(1, room - 1)) .. "…" end
  vim.wo[B.wins.ticket].winbar = " %#TBTitle#" .. esc(t.id) .. "%* · " .. esc(title) .. "%=%#TBDim#" .. hint .. " "
end

local function render_analysis(t)
  local buf, lines, hls = B.bufs.analysis, {}, {}
  local notes, job = t.notes or {}, B.jobs["a:" .. t.id]
  local a = nonil(notes.analysis)
  local function add(s, group) table.insert(lines, s); if group then hls[#lines - 1] = group end end
  B.spin.analysis = nil
  if job then
    add("")
    B.spin.analysis = { buf = B.bufs.analysis, row = #lines, text = " codex is reading the ticket and the code…", started = job.started }
    add("")
    add("")
    add("It takes a minute or two. You can keep browsing; it carries on in the background.", "TBDim")
  end
  if B.errors[t.id] then add("⚠ " .. B.errors[t.id], "TBErr"); add("") end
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
      add("5 blocks the work, 1 is nice to know. Answer them to the Coordinator (c): it records the decisions in the plan. Then a updates this.", "TBDim")
    end
  elseif not job then
    add("")
    add(t.state == "done" and "No analysis: this ticket is done. Press a to analyse it anyway."
      or "No analysis yet. It starts by itself if you stay on this ticket, or press a.", "TBDim")
  end
  put(buf, lines)
  for row, group in pairs(hls) do if type(row) == "number" then line_hl(buf, row, group) end end
  for _, imp in ipairs(hls.imp or {}) do mark(buf, imp[1], 0, 3, "TBImp" .. imp[2], 250) end
  if hls.size and a then mark(buf, hls.size, 0, #a.complexity + 2, "TBSize" .. a.complexity, 250) end
  local right = a and ("codex · " .. ago(notes.ts) .. " · a refresh · f refine") or "a analyse"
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
    mark(buf, nd.row, nd.bcol, nd.bcol + nd.blen, (nd.id == t.id) and "TBfocus" or STATE_HL[nd.state], 300)
    if nd.id == t.id then focus = nd end
  end
  local left = B.whole and " %#TBTitle#Whole plan%*"
    or (" %#TBTitle#Dependencies%* · needs ← %#TBTitle#" .. esc(t.id) .. "%* → unblocks")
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

-- A chat transcript into <buf>: entries {who, text}; labels[who] = {label, group}.
local function render_chat(buf, win, entries, labels, pending, queued, spin_key)
  local lines, hls = {}, {}
  local function add(s, group, len) table.insert(lines, s); if group then table.insert(hls, { #lines - 1, group, len }) end end
  for _, e in ipairs(entries) do
    local l = labels[e.who] or labels.default
    if e.who == "notice" then
      add(e.text, "TBDim")
    else
      local label = type(l[1]) == "function" and l[1](e) or l[1]
      local body = vim.split(e.text or "", "\n", { plain = true })
      if l.inline and #body > 0 then
        add(label .. " " .. body[1], l[2], #label)
        for i = 2, #body do add(body[i]) end
      else
        add(label, l[2], #label)
        for _, x in ipairs(body) do add(x) end
      end
    end
    add("")
  end
  B.spin[spin_key] = nil
  if pending then
    local l = labels[pending.who] or labels.default
    local label = type(l[1]) == "function" and l[1](pending) or l[1]
    add(label .. " " .. (vim.split(pending.text or "", "\n", { plain = true })[1] or ""), l[2], #label)
    B.spin[spin_key] = { buf = buf, row = #lines, text = pending.status, started = pending.started }
    add("")
  end
  for _, q in ipairs(queued or {}) do add("  (queued) " .. (vim.split(q.text, "\n", { plain = true })[1] or ""), "TBDim") end
  put(buf, lines)
  for _, h in ipairs(hls) do
    if h[3] then mark(buf, h[1], 0, h[3], h[2], 250) else line_hl(buf, h[1], h[2]) end
  end
  if valid(win) and vim.api.nvim_get_current_win() ~= win then
    pcall(vim.api.nvim_win_set_cursor, win, { math.max(1, #lines), 0 })
    -- the newest line at the bottom, so the pane is full of conversation (a newly opened window can
    -- otherwise end up scrolled with the last line at the top)
    pcall(vim.api.nvim_win_call, win, function() vim.cmd("normal! zb") end)
  end
end

render_coord = function()
  local entries = {}
  for _, e in ipairs(B.data.coordinator or {}) do
    if e.who == "coordinator" and e.text and e.text:find("BRIEF>>>", 1, true) then
      local body = e.text:match("BRIEF>>>(.-)<<<BRIEF") or ""
      local n = select(2, body:gsub("\n", "")) - 1
      e = vim.tbl_extend("force", e, { text = (e.text:gsub("BRIEF>>>.-<<<BRIEF",
        "▤ (briefing, " .. n .. " lines: it's at the top of the ticket's task chat)")) })
    end
    table.insert(entries, e)
  end
  local job = B.jobs.c
  local labels = {
    you = { "you ›", "TBYou", inline = true },
    coordinator = { "coordinator ›", "TBCoord" },
    default = { function(e) return e.who .. " agent ›" end, "TBAgent", inline = true },
  }
  if #entries == 0 and not job then
    entries = { { who = "notice", text = "The Coordinator knows the plan, briefs task agents and unblocks them. It never implements." },
      { who = "notice", text = "Ask it what to work on next, answer refinement questions, or press s on a ticket to start its task agent." } }
  end
  render_chat(B.bufs.coord, B.wins.coord, entries, labels,
    job and { who = job.from or "you", text = job.shown, status = " coordinator is thinking…", started = job.started },
    B.cq, "coord")
  local right = job and (SPIN[B.frame] .. " thinking") or "c message"
  vim.wo[B.wins.coord].winbar = " %#TBCoord#◆ Coordinator%* · claude%=%#TBDim#" .. right .. " · C new session "
end

render_task = function(t)
  if not valid(B.wins.task) then return end
  local notes = t.notes or {}
  local job, start = B.jobs["t:" .. t.id] or B.jobs["ap:" .. t.id], B.jobs["s:" .. t.id]
  local labels = {
    you = { "you ›", "TBYou", inline = true },
    coordinator = { "coordinator ›", "TBCoord", inline = true },
    briefing = { "▤ briefing from the Coordinator", "TBBrief" },
    agent = { t.id .. " agent ›", "TBAgent" },
    error = { "⚠", "TBErr", inline = true },
    default = { "?", "TBDim", inline = true },
  }
  local entries = vim.deepcopy(notes.task or {})
  labels.coordinator = { "coordinator ›", "TBCoord", inline = true }
  for _, e in ipairs(entries) do
    if e.who == "briefing" and e.text and e.text:sub(1, 1) == "/" then -- a path: show the file as it is now
      local body = nonil(notes.brief) and notes.brief:gsub("^# [^\n]*\n\n", "") or "(the file is gone)"
      e.text = vim.fn.fnamemodify(e.text, ":~") .. "\n\n" .. body
    end
  end
  if #entries > 0 and job and job.as then table.remove(entries) end -- the message in flight shows as pending
  local pending
  if job and not job.as then
    pending = { who = "notice", text = "", started = job.started, status = " the Coordinator is handling an approval…" }
    labels.notice = { "", "TBDim", inline = true }
  elseif job then
    pending = { who = job.as, text = job.text, started = job.started,
      status = (t.task_agent and t.task_agent.status == "blocked") and " stopped for an approval: the Coordinator is on it"
        or " task agent is working…" }
  elseif start then
    pending = { who = "notice", text = "", started = start.started, status = " " .. start.status }
    labels.notice = { "", "TBDim", inline = true }
  end
  render_chat(B.bufs.task, B.wins.task, entries, labels, pending, B.tq[t.id], "task")
  local a = t.task_agent
  local state = a and (a.status == "blocked" and (B.asked[t.id] and "%#TBWarn#needs you (see the Coordinator)%*"
    or "%#TBWarn#waiting for an approval%*") or esc(a.status or "?"))
    or (start and "starting") or "%#TBDim#not running · conversation kept%*"
  local keys = (a or start) and "i message · b re-brief · s its tab" or (t.state == "done" and "K learnings" or "s start a new agent")
  vim.wo[B.wins.task].winbar = " %#TBAgent#⚙ Task agent%* · " .. esc(t.id) .. " · codex · " .. state
    .. "%=%#TBDim#" .. keys .. " "
end

local function render_spinners()
  for _, sp in pairs(B.spin) do
    if sp and sp.buf and vim.api.nvim_buf_is_valid(sp.buf) and sp.row < vim.api.nvim_buf_line_count(sp.buf) then
      vim.bo[sp.buf].modifiable = true
      vim.api.nvim_buf_set_lines(sp.buf, sp.row, sp.row + 1, false, { SPIN[B.frame] .. sp.text .. " " .. elapsed(sp.started) })
      vim.bo[sp.buf].modifiable = false
      line_hl(sp.buf, sp.row, "TBAgent")
    end
  end
end

render = function()
  local t = cur()
  if not t then return end
  layout_task()
  render_ticket(t)
  render_analysis(t)
  render_graph(t)
  render_task(t)
end

-- ---------------------------------------------------------------------------
-- Task pane: the ticket's task-agent conversation; the message box only while an agent is running
-- ---------------------------------------------------------------------------

local function win_opts(win, o)
  local wo = vim.wo[win]
  wo.number, wo.relativenumber, wo.signcolumn, wo.foldcolumn = false, false, "no", "0"
  wo.cursorline, wo.wrap, wo.linebreak, wo.spell, wo.list = o.cursorline or false, o.wrap or false, true, false, false
  wo.conceallevel = 2
  wo.winfixwidth, wo.winfixheight = o.fixw or false, o.fixh or false
end

local function graph_height(t)
  local dag = graph_data(t)
  return math.min(math.max(#dag.lines + 1, 5), 12)
end

layout_task = function()
  local t = cur()
  -- live: an agent is running (or starting), so it can be messaged. The conversation stays visible after
  -- its agent is gone (e.g. cleaned up), read-only: it's kept in the ticket's notes.
  local live = t and (t.task_agent ~= nil or B.jobs["s:" .. t.id] ~= nil)
  local show = live or (t and #((t.notes or {}).task or {}) > 0)
  local here = vim.api.nvim_get_current_win()
  if show and not valid(B.wins.task) then
    B.wins.task = vim.api.nvim_open_win(B.bufs.task, false, { split = "below", win = B.wins.graph })
    win_opts(B.wins.task, { wrap = true })
  end
  if live and not valid(B.wins.tinput) then
    B.wins.tinput = vim.api.nvim_open_win(B.bufs.tinput, false, { split = "below", win = B.wins.task })
    win_opts(B.wins.tinput, { wrap = true, fixh = true })
    vim.wo[B.wins.tinput].winbar = "%#TBDim# Enter send to the task agent · Tab next pane · Esc back to the list "
    vim.api.nvim_win_set_height(B.wins.tinput, 2)
  elseif not live and valid(B.wins.tinput) then
    if here == B.wins.tinput then
      vim.cmd("stopinsert")
      vim.api.nvim_set_current_win(B.wins.list)
    end
    pcall(vim.api.nvim_win_close, B.wins.tinput, true)
    B.wins.tinput = nil
  end
  if not show and valid(B.wins.task) then
    if vim.api.nvim_get_current_win() == B.wins.task then vim.api.nvim_set_current_win(B.wins.list) end
    pcall(vim.api.nvim_win_close, B.wins.task, true)
    B.wins.task = nil
  end
  if valid(B.wins.graph) and t then
    if show then vim.api.nvim_win_set_height(B.wins.graph, graph_height(t)) end
    vim.api.nvim_win_set_height(B.wins.ticket, B.top_h)
  end
end

-- ---------------------------------------------------------------------------
-- Agents
-- ---------------------------------------------------------------------------

local analyze, coord_send, task_send, start_task

local function job_done(key)
  B.jobs[key] = nil
  if not alive(B) then return end
  render_list()
  render()
  render_coord()
end

analyze = function(id, auto)
  local b, key = B, "a:" .. id
  if b.jobs[key] then
    if not auto then vim.notify("codex is already analysing " .. id) end
    return
  end
  b.jobs[key] = { started = os.time() }
  b.errors[id] = nil
  render_list()
  if b.cur == id then render() end
  backend({ "analyze", id }, nil, function(res)
    if not alive(b) then return end
    local t = b.by_id[id]
    if res.code == 0 then
      local ok, data = pcall(vim.json.decode, res.stdout)
      if ok and t then
        data.brief, data.task = (t.notes or {}).brief, (t.notes or {}).task
        t.notes = data
      else
        b.errors[id] = "couldn't read the analysis"
      end
    else
      b.errors[id] = err_of(res)
    end
    job_done(key)
    if b.cur ~= id then vim.notify("Analysis of " .. id .. " is ready.") end
  end)
end

local function refresh_notes(id, done)
  local b = B
  backend({ "notes", id }, nil, function(res)
    if not alive(b) or res.code ~= 0 then return end
    local ok, data = pcall(vim.json.decode, res.stdout)
    if not ok then return end
    if b.by_id[id] then b.by_id[id].notes = data.notes end
    if not b.jobs.c then b.data.coordinator = data.coordinator end
    render_list() -- its badges (the learned lightbulb) come from the notes
    render()
    render_coord()
    if done then done() end
  end)
end

-- After a task agent's turn: what it reported, and what needs the user.
local function after_turn(id, data, hop)
  local b = B
  if nonil(data.needs_user) then
    b.asked[id] = true
    vim.notify(id .. "'s task agent needs a decision from you: see the Coordinator.", vim.log.levels.WARN)
  end
  for _, e in ipairs(data.escalations or {}) do
    if (hop or 0) + 1 > MAX_HOPS then
      vim.notify(id .. "'s question to the Coordinator wasn't forwarded (enough back and forth).")
    else
      coord_send({ text = e, from = id, hop = (hop or 0) + 1 })
    end
  end
end

-- The agent waits on an approval prompt: the Coordinator decides (or apply its decision), then
-- the turn is seen through.
local function approve(id, decision, text)
  local b, key = B, "ap:" .. id
  if b.jobs[key] or b.jobs["t:" .. id] then return end
  b.jobs[key] = { started = os.time() }
  b.asked[id] = nil
  render_list()
  if b.cur == id then render() end
  local args = { "approve", id }
  if decision then vim.list_extend(args, { "--decision", decision }) end
  backend(args, { stdin = text or "" }, function(res)
    if not alive(b) then return end
    local ok, data = pcall(vim.json.decode, res.stdout or "")
    b.jobs[key] = nil
    refresh_notes(id)
    render_list()
    if res.code == 0 and ok then
      after_turn(id, data, 0)
    else
      vim.notify(id .. ": " .. err_of(res), vim.log.levels.ERROR)
    end
  end)
end

local function notice(text)
  table.insert(B.data.coordinator, { who = "notice", text = text })
end

-- msg: {text, from = ticket id (a task agent's escalation), brief = ticket id, hop, done = fn(result)}
coord_send = function(msg)
  local b = B
  if b.jobs.c then
    table.insert(b.cq, msg)
    render_coord()
    return
  end
  local shown = msg.brief and ("Brief " .. msg.brief .. "'s task agent." .. (msg.text ~= "" and (" " .. msg.text) or ""))
    or msg.refine and ("Refine " .. msg.refine .. ".") or msg.text
  b.jobs.c = { started = os.time(), from = msg.from, shown = shown }
  render_coord()
  local args = { "coord" }
  if msg.from then vim.list_extend(args, { "--from", msg.from }) end
  if msg.brief then vim.list_extend(args, { "--brief", msg.brief }) end
  if msg.refine then vim.list_extend(args, { "--refine", msg.refine }) end
  backend(args, { stdin = msg.text or "" }, function(res)
    if not alive(b) then return end
    local out
    if res.code == 0 then
      local ok, data = pcall(vim.json.decode, res.stdout)
      out = ok and data or nil
    end
    if out then
      table.insert(b.data.coordinator, { who = msg.from or "you", text = shown, ts = os.time() })
      table.insert(b.data.coordinator, { who = "coordinator", text = out.reply, ts = os.time() })
      if nonil(out.brief) and b.by_id[out.brief] then
        local t = b.by_id[out.brief]
        t.notes = t.notes or {}
        t.notes.brief, t.notes.brief_path = out.brief_text, out.brief_path
      end
      for _, l in ipairs(out.learnings or {}) do
        notice("▤ key learnings saved: " .. vim.fn.fnamemodify(l.path, ":~") .. " (K on " .. l.ticket .. ")")
        if b.by_id[l.ticket] then refresh_notes(l.ticket) end
      end
      if nonil(out.retro) then notice("▤ retro saved: " .. vim.fn.fnamemodify(out.retro, ":~")) end
      for _, br in ipairs(out.briefs or {}) do -- briefings it wrote, saved to the ticket's file
        local t = b.by_id[br.ticket]
        if t then
          t.notes = t.notes or {}
          t.notes.brief, t.notes.brief_path = br.text, br.path
          if not msg.brief and t.task_agent then
            task_send(br.ticket, br.path, "briefing", 0) -- a running agent re-reads it
          end
        end
      end
      for _, id in ipairs(out.starts or {}) do -- "START T10": hand the ticket to a task agent
        local t = b.by_id[id]
        if t and not t.task_agent then
          notice("▶ starting the " .. id .. " task agent")
          vim.schedule(function() if alive(b) then start_task(id) end end)
        end
      end
      for _, d in ipairs(out.decisions or {}) do
        local t = b.by_id[d.ticket]
        if d.decision ~= "ASK USER" and t and t.task_agent and t.task_agent.status == "blocked" then
          notice((d.decision == "APPROVE" and "✓ approving " or "✗ denying ") .. d.ticket .. "'s request")
          approve(d.ticket, d.decision, d.text)
        end
      end
      for _, f in ipairs(out.forwards or {}) do
        local t = b.by_id[f.ticket]
        if not t then
          notice("(" .. f.ticket .. " isn't in this plan; message not delivered)")
        elseif not t.task_agent then
          notice("(" .. f.ticket .. " has no task agent; message not delivered)")
        elseif (msg.hop or 0) + 1 > MAX_HOPS then
          notice("(not forwarded to " .. f.ticket .. ": the agents have gone back and forth enough; over to you)")
        else
          notice("→ delivered to the " .. f.ticket .. " task agent")
          task_send(f.ticket, f.text, "coordinator", (msg.hop or 0) + 1)
        end
      end
    else
      table.insert(b.data.coordinator, { who = msg.from or "you", text = shown, ts = os.time() })
      notice("⚠ " .. err_of(res))
    end
    job_done("c")
    if msg.done then msg.done(out) end
    if #b.cq > 0 then coord_send(table.remove(b.cq, 1)) end
  end)
end

-- as: you, coordinator or briefing
task_send = function(id, text, as, hop)
  local b, key = B, "t:" .. id
  local t = b.by_id[id]
  if not t then return end
  if b.jobs[key] then
    b.tq[id] = b.tq[id] or {}
    table.insert(b.tq[id], { text = text, as = as, hop = hop })
    if b.cur == id then render_task(t) end
    return
  end
  t.notes = t.notes or {}
  t.notes.task = t.notes.task or {}
  table.insert(t.notes.task, { who = as, text = text, ts = os.time() })
  b.jobs[key] = { started = os.time(), as = as, text = text }
  render_list()
  if b.cur == id then render() end
  backend({ "task-send", id, "--as", as }, { stdin = text }, function(res)
    if not alive(b) then return end
    t = b.by_id[id]
    t.notes = t.notes or {}
    t.notes.task = t.notes.task or {}
    local ok, data = pcall(vim.json.decode, res.stdout or "")
    if res.code ~= 0 or not ok then
      table.insert(t.notes.task, { who = "error", text = err_of(res), ts = os.time() })
    end
    job_done(key)
    refresh_notes(id)
    if res.code == 0 and ok then after_turn(id, data, hop) end
    if b.cur ~= id then vim.notify("The " .. id .. " task agent replied.") end
    local q = b.tq[id]
    if q and #q > 0 then
      local nxt = table.remove(q, 1)
      task_send(id, nxt.text, nxt.as, nxt.hop)
    end
  end)
end

local function focus_agent_tab(t)
  if t.task_agent and t.task_agent.pane then
    vim.system({ "herdr", "agent", "focus", t.task_agent.pane })
  end
end

start_task = function(id)
  local b, t = B, B.by_id[id]
  if t.task_agent then return focus_agent_tab(t) end
  if not b.data.herdr then return vim.notify("Task agents run in herdr tabs: open Neovim inside herdr.", vim.log.levels.WARN) end
  if not nonil(b.data.plan.repo) then
    return vim.notify("This plan isn't tied to a repository: add `repo: <path>` to its front matter.", vim.log.levels.WARN)
  end
  if b.jobs["s:" .. id] then return end
  local key = "s:" .. id
  local function launch()
    b.jobs[key] = { started = os.time(), status = "creating the worktree and starting codex in a herdr tab…" }
    render()
    backend({ "task-start", id }, nil, function(res)
      if not alive(b) then return end
      local data
      if res.code == 0 then
        local ok, d = pcall(vim.json.decode, res.stdout)
        data = ok and d or nil
      end
      b.jobs[key] = nil
      t = b.by_id[id]
      if not data then
        vim.notify(id .. ": " .. err_of(res), vim.log.levels.ERROR)
        render()
        return
      end
      t.task_agent = { pane = data.pane, status = data.waiting and "blocked" or "idle" }
      t.worktree, t.branch = data.worktree, data.branch
      render_list()
      local briefed = false
      for _, e in ipairs((t.notes or {}).task or {}) do if e.who == "briefing" then briefed = true end end
      if briefed then render(); return end
      if data.waiting then -- a startup prompt in its tab; the briefing goes out once it's ready
        b.brief_when_ready[id] = true
        t.notes.task = t.notes.task or {}
        table.insert(t.notes.task, { who = "error", text = "Codex is asking you something in its herdr tab before it starts "
          .. "(press s to see it; usually whether to trust the folder). The briefing goes out once it's ready." })
        render()
        return
      end
      task_send(id, t.notes.brief_path, "briefing", 0)
    end)
  end
  if t.notes and nonil(t.notes.brief) then return launch() end
  b.jobs[key] = { started = os.time(), status = "the Coordinator is writing the briefing…" }
  render()
  coord_send({ brief = id, text = "", hop = 0, done = function(out)
    if not alive(b) then return end
    b.jobs[key] = nil
    if out and nonil(out.brief) then
      launch()
    else
      render()
      vim.notify("The Coordinator needs something before it can brief " .. id .. ": see its chat.", vim.log.levels.WARN)
    end
  end })
end

-- Replace the Coordinator's session with a fresh one that catches up from a handoff note.
local function handoff()
  local b = B
  if b.jobs.c then return vim.notify("The Coordinator is busy; try again when it's done.") end
  if vim.fn.confirm("Hand over to a new Coordinator session?\nThe current one writes a handoff note, and a fresh one "
      .. "catches up from it, the plan and the conversation so far.", "&Yes\n&No", 2) ~= 1 then
    return
  end
  b.jobs.c = { started = os.time(), shown = "Hand over to a new Coordinator session." }
  render_coord()
  backend({ "coord-handoff" }, nil, function(res)
    if not alive(b) then return end
    b.jobs.c = nil
    if res.code ~= 0 then
      notice("⚠ " .. err_of(res))
      render_coord()
    end
    refresh_notes(b.cur)
    if res.code == 0 then vim.notify("New Coordinator session: it has caught up (see its chat).") end
    if #b.cq > 0 then coord_send(table.remove(b.cq, 1)) end
  end)
end

local function open_file(path)
  vim.cmd("tabnew " .. vim.fn.fnameescape(path))
  vim.bo.bufhidden = "wipe"
  vim.keymap.set("n", "q", "<cmd>tabclose<cr>", { buffer = true, nowait = true, silent = true })
  vim.wo.winbar = "%#TBDim# " .. vim.fn.fnamemodify(path, ":~") .. "%=q back to the board "
end

-- The ticket's key learnings: open them if written, else have the Coordinator write them.
local function learnings(id, auto)
  local b, key = B, "k:" .. id
  local t = b.by_id[id]
  local path = t.notes and nonil(t.notes.learnings_path)
  if path and not auto then return open_file(path) end
  if b.jobs[key] then return end
  b.jobs[key] = { started = os.time() }
  render_list()
  if not auto then vim.notify("The Coordinator is writing " .. id .. "'s key learnings…") end
  backend({ "learnings", id }, nil, function(res)
    if not alive(b) then return end
    b.jobs[key] = nil
    local ok, data = pcall(vim.json.decode, res.stdout or "")
    if res.code == 0 and ok and b.by_id[id] then -- show the lightbulb now; the full notes follow
      b.by_id[id].notes = b.by_id[id].notes or {}
      b.by_id[id].notes.learnings_path = data.path
    end
    refresh_notes(id)
    render_list()
    if res.code == 0 and ok then
      vim.notify(id .. "'s key learnings are in " .. vim.fn.fnamemodify(data.path, ":~") .. " (K opens them).")
    else
      vim.notify(id .. ": " .. err_of(res), vim.log.levels.ERROR)
    end
  end)
end

local function retro()
  local b = B
  if b.jobs.c or b.jobs.retro then return vim.notify("The Coordinator is busy; try again when it's done.") end
  if vim.fn.confirm("Run a retro?\nThe Coordinator asks each running task agent, reads the tickets' conversations and "
      .. "learnings, and writes retro-<date>.md.", "&Yes\n&No", 2) ~= 1 then
    return
  end
  b.jobs.retro = { started = os.time() }
  b.jobs.c = { started = os.time(), shown = "Run a retro with the task agents." }
  render_coord()
  backend({ "retro" }, nil, function(res)
    if not alive(b) then return end
    b.jobs.retro, b.jobs.c = nil, nil
    local ok, data = pcall(vim.json.decode, res.stdout or "")
    refresh_notes(b.cur)
    if res.code == 0 and ok then
      vim.notify("Retro saved: " .. vim.fn.fnamemodify(data.path, ":~"))
      open_file(data.path)
    else
      notice("⚠ " .. err_of(res))
      render_coord()
    end
    if #b.cq > 0 then coord_send(table.remove(b.cq, 1)) end
  end)
end

-- The Coordinator asks the ticket's refinement questions one at a time; answer in its chat.
local function refine(id)
  if not id then return end
  coord_send({ refine = id, text = "", hop = 0 })
  if valid(B.wins.cinput) then
    vim.api.nvim_set_current_win(B.wins.cinput)
    vim.cmd("startinsert!")
  end
end

local function rebrief(id)
  local t = B.by_id[id]
  coord_send({ brief = id, text = t.task_agent and "Its task agent is already running: write an updated briefing." or "", hop = 0,
    done = function(out)
      if out and nonil(out.brief) and alive(B) and B.by_id[id].task_agent then
        task_send(id, out.brief_path, "briefing", 0) -- the agent is told to re-read the file
      end
    end })
end

-- Start the analysis by itself after a short stay on an open ticket without a current one.
local function schedule_auto(id)
  if B.dwell then B.dwell:stop() end
  local t = B.by_id[id]
  local a = nonil(t.notes and t.notes.analysis)
  local outdated = t.notes and t.notes.outdated
  if t.state == "done" or (a and not outdated) or B.jobs["a:" .. id] or B.errors[id] then return end
  local b = B
  b.dwell = vim.defer_fn(function()
    if alive(b) and b.cur == id and not b.jobs["a:" .. id] then analyze(id, true) end
  end, 1500)
end

-- Poll herdr for task agents (started elsewhere, finished, waiting for approval).
local function poll_agents()
  local b = B
  if not alive(b) or b.polling then return end
  b.polling = true
  backend({ "agents" }, nil, function(res)
    b.polling = false
    if not alive(b) or res.code ~= 0 then return end
    local ok, all = pcall(vim.json.decode, res.stdout)
    if not ok then return end
    local data = all.agents or {}
    if not b.jobs.c and #(all.coordinator or {}) ~= #(b.data.coordinator or {}) then
      b.data.coordinator = all.coordinator
      render_coord()
    end
    local changed = false
    for id, a in pairs(data) do
      local t = b.by_id[id]
      if t then
        local new = nonil(a)
        local old = t.task_agent
        if (old == nil) ~= (new == nil) or (old and new and (old.status ~= new.status or old.pane ~= new.pane)) then
          changed = true
        end
        t.task_agent = new
        if not new or new.status ~= "blocked" then b.asked[id] = nil end
        if new and new.status == "blocked" and not b.asked[id] and not b.jobs["t:" .. id]
          and not b.jobs["ap:" .. id] and not b.jobs["s:" .. id] and not b.brief_when_ready[id] then
          approve(id) -- an approval prompt nobody is handling: over to the Coordinator
        end
        if new and new.status ~= "blocked" and new.status ~= "working" and b.brief_when_ready[id] then
          b.brief_when_ready[id] = nil
          task_send(id, t.notes.brief_path, "briefing", 0)
        end
      end
    end
    if changed then
      render_list()
      render()
    end
  end)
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

local function graph_width() return math.max(50, vim.api.nvim_win_get_width(B.wins.graph) - 2) end

local function set_levels(delta)
  if B.whole then return end
  local id = B.cur
  local up = math.max(1, (B.up[id] or 1) + delta)
  if up == (B.up[id] or 1) then return end
  local dag = B.dags[id] or B.by_id[id].dag
  if delta > 0 and not dag.hidden_up then return vim.notify("Nothing more upstream of " .. id .. ".") end
  B.up[id] = up
  local res = backend({ "dag", id, "--up", tostring(up), "--width", tostring(graph_width()) }):wait()
  if res.code == 0 then
    B.dags[id] = vim.json.decode(res.stdout)
    render()
  end
end

local function load(plan, width)
  local res = vim.system({ python(), SCRIPT, "data", "--plan", plan, "--width", tostring(width) }, { text = true }):wait()
  if res.code ~= 0 then
    vim.notify("tickets: " .. err_of(res), vim.log.levels.ERROR)
    return nil
  end
  local ok, data = pcall(vim.json.decode, res.stdout)
  if not ok then
    vim.notify("tickets: couldn't read the ticket data", vim.log.levels.ERROR)
    return nil
  end
  return data
end

local function plan_mtime() return vim.fn.getftime(vim.fn.resolve(B.plan)) end

local function set_data(data)
  B.mtime = plan_mtime()
  B.data = data
  B.data.coordinator = B.data.coordinator or {}
  B.by_id = {}
  for _, t in ipairs(data.tickets) do
    t.task_agent = nonil(t.task_agent)
    B.by_id[t.id] = t
  end
  B.dags = {}
end

local function reload()
  local keep, was = {}, {}
  for id, t in pairs(B.by_id) do keep[id], was[id] = t.notes, t.state end
  local coord = B.data.coordinator
  local data = load(B.plan, graph_width())
  if not data then return end
  set_data(data)
  for id, t in pairs(B.by_id) do -- keep what's in flight: answers land in the store anyway
    if ticket_busy(id) and keep[id] then t.notes = keep[id] end
  end
  if B.jobs.c then B.data.coordinator = coord end
  for id, t in pairs(B.by_id) do
    local n = t.notes or {}
    if t.state == "done" and was[id] and was[id] ~= "done" and #(n.task or {}) > 0 and not nonil(n.learnings_path) then
      learnings(id, true) -- worked on through the board and just finished
    end
  end
  render_list()
  render_coord()
  select(B.by_id[B.cur] and B.cur or data.tickets[1].id, true)
end

-- ---------------------------------------------------------------------------
-- Layout and keys
-- ---------------------------------------------------------------------------

local function open_in_plan(t)
  local path = B.data.plan.path
  vim.cmd("tabclose")
  vim.cmd("edit " .. vim.fn.fnameescape(path))
  vim.api.nvim_win_set_cursor(0, { t.line, 0 })
  vim.cmd("normal! zt")
end

local function close()
  if B then B.closed = true end
  if B and B.timer then pcall(function() B.timer:stop(); B.timer:close() end) end
  if B and vim.api.nvim_tabpage_is_valid(B.tab) then
    if #vim.api.nvim_list_tabpages() > 1 then vim.cmd("tabclose") else vim.cmd("enew") end
  end
  B = nil
end

local ORDER = { "list", "ticket", "analysis", "graph", "task", "tinput", "coord", "cinput" }

local function cycle(dir)
  local w = vim.api.nvim_get_current_win()
  local names = {}
  for _, name in ipairs(ORDER) do if valid(B.wins[name]) then table.insert(names, name) end end
  local i = 1
  for k, name in ipairs(names) do if B.wins[name] == w then i = k end end
  local name = names[(i - 1 + dir) % #names + 1]
  vim.cmd("stopinsert")
  vim.api.nvim_set_current_win(B.wins[name])
  if name == "tinput" or name == "cinput" then vim.cmd("startinsert!") end
end

local function focus_input(name)
  if name == "tinput" and not valid(B.wins.tinput) then
    return vim.notify(B.cur .. " has no task agent running. Press s to start one.")
  end
  vim.api.nvim_set_current_win(B.wins[name])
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
  local panes = { "list", "ticket", "analysis", "graph", "task", "coord" }
  map(panes, "q", close)
  map(panes, "<Tab>", function() cycle(1) end)
  map(panes, "<S-Tab>", function() cycle(-1) end)
  map(panes, "i", function() focus_input("tinput") end)
  map(panes, "c", function() focus_input("cinput") end)
  map(panes, "s", function() start_task(B.cur) end)
  map(panes, "b", function() rebrief(B.cur) end)
  map(panes, "f", function() refine(B.cur) end)
  map(panes, "C", handoff)
  map(panes, "K", function() learnings(B.cur) end)
  map(panes, "R", retro)
  map(panes, "a", function() analyze(B.cur) end)
  map(panes, "r", reload)
  map(panes, "+", function() set_levels(1) end)
  map(panes, "-", function() set_levels(-1) end)
  map(panes, "w", function() B.whole = not B.whole; render() end)
  map(panes, "o", function() open_in_plan(cur()) end)
  map(panes, "p", function() close(); M.open() end)
  map(panes, "D", function()
    local t = cur()
    if not nonil(t.branch) then return vim.notify(t.id .. " has no branch yet") end
    close()
    vim.cmd("DiffviewOpen main..." .. t.branch)
  end)
  map(panes, "L", function()
    local t = cur()
    if not nonil(t.worktree) then return vim.notify(t.id .. " has no worktree yet") end
    local prev = vim.fn.getcwd()
    vim.cmd("cd " .. vim.fn.fnameescape(t.worktree))
    vim.cmd("LazyGit")
    vim.cmd("cd " .. vim.fn.fnameescape(prev))
  end)
  map({ "list" }, "<CR>", function() open_in_plan(cur()) end)
  map({ "graph" }, "<CR>", function()
    local nd = node_under_cursor()
    if nd then
      B.whole = false
      select(nd.id, true)
    end
  end)
  for _, input in ipairs({ "tinput", "cinput" }) do
    map({ input }, "<Tab>", function() cycle(1) end, { "n", "i" })
    map({ input }, "<S-Tab>", function() cycle(-1) end, { "n", "i" })
    map({ input }, "<Esc>", function()
      vim.cmd("stopinsert")
      vim.api.nvim_set_current_win(B.wins.list)
    end, { "n", "i" })
    map({ input }, "q", close)
  end
end

local function prompt_buf(name, prompt, on_send)
  local buf = vim.api.nvim_create_buf(false, true)
  vim.bo[buf].bufhidden = "hide"
  vim.bo[buf].buftype = "prompt"
  pcall(vim.api.nvim_buf_set_name, buf, name)
  vim.fn.prompt_setprompt(buf, prompt)
  vim.fn.prompt_setcallback(buf, function(text)
    text = vim.trim(text or "")
    if text ~= "" then on_send(text) end
    vim.schedule(function() -- keep only the empty prompt line: what was sent shows in the chat
      if vim.api.nvim_buf_is_valid(buf) and vim.api.nvim_buf_line_count(buf) > 1 then
        vim.api.nvim_buf_set_lines(buf, 0, -2, false, {})
      end
    end)
  end)
  return buf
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
    local code = nonil(p.repo) and vim.fn.fnamemodify(p.repo, ":~") or "no code"
    return string.format("%s  ·  %d/%d done  ·  %s  ·  %s", p.title, p.done, p.tickets, code, ago(p.mtime))
  end
  if not pcall(require, "telescope") then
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
      entry_maker = function(p) return { value = p, display = label(p), ordinal = p.title .. " " .. p.name, path = p.path } end,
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
  local coord_w = math.max(48, math.floor(vim.o.columns * 0.27))
  local width_guess = math.max(50, vim.o.columns - LIST_W - coord_w - 4)
  local data = load(plan, width_guess)
  if not data then return end

  vim.cmd("tabnew")
  B = { tab = vim.api.nvim_get_current_tabpage(), cwd = vim.fn.getcwd(), plan = plan, bufs = {}, wins = {},
        jobs = {}, cq = {}, tq = {}, brief_when_ready = {}, asked = {}, errors = {}, up = {}, dags = {}, spin = {}, frame = 1, whole = false }
  set_data(data)
  local b, wins, bufs = B, B.wins, B.bufs
  bufs.list = scratch("tickets://list")
  bufs.ticket = scratch("tickets://ticket", "markdown")
  bufs.analysis = scratch("tickets://analysis", "markdown")
  bufs.graph = scratch("tickets://graph")
  bufs.task = scratch("tickets://task", "markdown", true)
  bufs.coord = scratch("tickets://coordinator", "markdown")
  bufs.tinput = prompt_buf("tickets://task-input", "task › ", function(text) task_send(B.cur, text, "you", 0) end)
  bufs.cinput = prompt_buf("tickets://coordinator-input", "you › ", function(text) coord_send({ text = text, hop = 0 }) end)

  local empty = vim.api.nvim_get_current_buf()
  wins.list = vim.api.nvim_get_current_win()
  vim.api.nvim_win_set_buf(wins.list, bufs.list)
  pcall(vim.api.nvim_buf_delete, empty, { force = true })
  vim.cmd("rightbelow vsplit")
  wins.ticket = vim.api.nvim_get_current_win()
  vim.api.nvim_win_set_buf(wins.ticket, bufs.ticket)
  vim.cmd("rightbelow vsplit")
  wins.coord = vim.api.nvim_get_current_win()
  vim.api.nvim_win_set_buf(wins.coord, bufs.coord)
  vim.cmd("rightbelow split")
  wins.cinput = vim.api.nvim_get_current_win()
  vim.api.nvim_win_set_buf(wins.cinput, bufs.cinput)
  vim.api.nvim_set_current_win(wins.ticket)
  vim.cmd("rightbelow split")
  wins.graph = vim.api.nvim_get_current_win()
  vim.api.nvim_win_set_buf(wins.graph, bufs.graph)
  vim.api.nvim_set_current_win(wins.ticket)
  vim.cmd("rightbelow vsplit")
  wins.analysis = vim.api.nvim_get_current_win()
  vim.api.nvim_win_set_buf(wins.analysis, bufs.analysis)

  local total = vim.o.lines - vim.o.cmdheight - 2
  vim.api.nvim_win_set_width(wins.list, LIST_W)
  vim.api.nvim_win_set_width(wins.coord, coord_w)
  vim.api.nvim_win_set_height(wins.cinput, 3)
  B.top_h = math.floor(total * 0.42)
  vim.api.nvim_win_set_height(wins.ticket, B.top_h)
  vim.api.nvim_win_set_width(wins.ticket, math.floor((vim.o.columns - LIST_W - coord_w) * 0.55))

  win_opts(wins.list, { cursorline = true, fixw = true })
  win_opts(wins.ticket, { wrap = true })
  win_opts(wins.analysis, { wrap = true })
  win_opts(wins.graph, {})
  win_opts(wins.coord, { wrap = true, fixw = true })
  win_opts(wins.cinput, { wrap = true, fixh = true })
  vim.wo[wins.cinput].winbar = "%#TBDim# Enter send to the Coordinator · Esc back to the list "

  local open = 0
  for _, t in ipairs(data.tickets) do if t.state ~= "done" then open = open + 1 end end
  vim.wo[wins.list].winbar = " %#TBTitle#" .. esc(data.plan.title) .. "%*%=%#TBDim#" .. open .. "/" .. #data.tickets .. " open "

  if graph_width() < width_guess - 4 then -- the graph was drawn for a guessed width
    local again = load(plan, graph_width())
    if again then set_data(again) end
  end
  keys()
  render_list()
  render_coord()

  local start
  for _, state in ipairs({ "progress", "review", "ready" }) do
    for _, t in ipairs(data.tickets) do if not start and t.state == state then start = t.id end end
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
  local saved = vim.o.laststatus
  vim.o.laststatus = 3
  local grp = vim.api.nvim_create_augroup("ticket_board", { clear = true })
  vim.api.nvim_create_autocmd("TabLeave", { group = grp, callback = function()
    if alive(b) and vim.api.nvim_get_current_tabpage() == b.tab then vim.o.laststatus = saved end
  end })
  vim.api.nvim_create_autocmd("TabEnter", { group = grp, callback = function()
    if alive(b) and vim.api.nvim_get_current_tabpage() == b.tab then vim.o.laststatus = 3 end
  end })
  vim.api.nvim_create_autocmd("TabClosed", { group = grp, callback = function()
    if not vim.api.nvim_tabpage_is_valid(b.tab) then
      vim.o.laststatus = saved
      b.closed = true
      if b.timer then pcall(function() b.timer:stop(); b.timer:close() end) end
      if B == b then B = nil end
    end
  end })
  local ticks = 0
  B.timer = vim.uv.new_timer()
  B.timer:start(120, 120, vim.schedule_wrap(function()
    if not alive(b) then return end
    ticks = ticks + 1
    if next(b.jobs) then
      b.frame = b.frame % #SPIN + 1
      render_spinners()
      if ticks % 4 == 0 then render_list() end
    end
    if ticks % 40 == 0 then -- every ~5s
      poll_agents()
      if plan_mtime() ~= b.mtime and not b.jobs.c then
        reload()
      end
    end
  end))
end

-- Open the board on one plan (e.g. one the research board just signed off).
function M.open_plan(path)
  set_hl()
  if B and alive(B) then
    if B.plan == path then return vim.api.nvim_set_current_tabpage(B.tab) end
    vim.api.nvim_set_current_tabpage(B.tab)
    close()
  end
  open_plan(path)
end

return M
