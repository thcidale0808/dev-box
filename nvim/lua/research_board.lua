-- Research board (Space fr): research an idea with an agent, get grilled one question at a time, and shape
-- the result into a plan of tickets that the ticket board (Space ft) runs. Backend: ~/.config/research/research.py.
--
--  ┌ 1 Problem & goal ──────┬ 4 Tasks ──────────────┬ 6 Question ──────────┐
--  │ problem statement      │ T1 title         ← T0 │ ❓ the one being asked│
--  ├ 2 Solution ────────────┤                       │ ➡️ recommendation     │
--  │ bullets                ├ 5 Task ───────────────┼ 7 Researcher ────────┤
--  ├ 3 Sources ─────────────┤ do, accept, deps …    │ chat                 │
--  │ ↗ online  ⌂ internal   │                       ├ you › ───────────────┤
--  └────────────────────────┴───────────────────────┴──────────────────────┘
--
-- Everything stays in the idea's folder, ~/notes/research/<slug>/: research.md (the document, which the researcher
-- keeps up to date), chat.md (the conversation) and notes/ (the researcher's longer notes). Signing off (S) writes
-- the plan to ~/notes/plans/<slug>.md, in the ticket board's format.
--
--   c     message the researcher            y   yes: accept the recommended answer to the current question
--   a     ask about the item under the cursor (task, source, question, decision)
--   R     research something further          D   draft or redo the tickets now
--   S     sign off: write the plan             T   open the signed-off plan on the ticket board
--   Enter open a source / go to a task's details        z   zoom the pane      1-7 jump to a pane
--   e     edit research.md    N  the researcher's notes    p  another research    r  reload    ?  keys    q  close

local M = {}
local SCRIPT = vim.fn.expand("~/.config/research/research.py")
local ns = vim.api.nvim_create_namespace("research_board")
local SPIN = { "⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏" }
local STAGES = { "research", "grilling", "drafting", "ready", "signed off" }
local STATUS_ICON = { todo = "○", ["in progress"] = "◐", ["in review"] = "◑", done = "●" }
local ORDER = { "problem", "solution", "sources", "tasks", "detail", "questions", "chat", "input" }
local TITLES = { problem = "Problem & goal", solution = "Solution", sources = "Sources", tasks = "Tasks",
  detail = "Task", questions = "Question", chat = "Researcher" }
-- which panes show which sections of research.md (to mark what the researcher just changed)
local PANE_OF = { Problem = "problem", Goal = "problem", Solution = "solution", Decisions = "questions",
  ["Open questions"] = "questions", ["External sources"] = "sources", ["Internal sources"] = "sources",
  Tickets = "tasks" }
local R -- the open board

local function set_hl()
  local hl = vim.api.nvim_set_hl
  hl(0, "RBTitle", { fg = "#7aa2f7", bold = true })
  hl(0, "RBDim", { fg = "#565f89", italic = true })
  hl(0, "RBFaint", { fg = "#565f89" })
  hl(0, "RBYou", { fg = "#7aa2f7", bold = true })
  hl(0, "RBAgent", { fg = "#7dcfff", bold = true })
  hl(0, "RBQuestion", { fg = "#e0af68", bold = true })
  hl(0, "RBRec", { fg = "#9ece6a" })
  hl(0, "RBChanged", { fg = "#ff9e64", bold = true })
  hl(0, "RBId", { fg = "#bb9af7", bold = true })
  hl(0, "RBWeb", { fg = "#7dcfff" })
  hl(0, "RBLocal", { fg = "#9ece6a" })
  hl(0, "RBNote", { fg = "#a9b1d6", italic = true })
  hl(0, "RBStage", { fg = "#565f89" })
  hl(0, "RBStageNow", { fg = "#1a1b26", bg = "#7aa2f7", bold = true })
  hl(0, "RBStageDone", { fg = "#9ece6a" })
  hl(0, "RBErr", { fg = "#f7768e" })
end

-- ---------------------------------------------------------------------------
-- Helpers
-- ---------------------------------------------------------------------------

local function valid(win) return win and vim.api.nvim_win_is_valid(win) end
local function alive(r) return r and r == R and not r.closed and vim.api.nvim_tabpage_is_valid(r.tab) end
local function nonil(v) if v == vim.NIL then return nil end return v end
local function python() return vim.fn.exepath("python3") ~= "" and vim.fn.exepath("python3") or "python3" end
local function err_of(res) return vim.trim((res.stderr ~= "" and res.stderr) or res.stdout or "failed") end
local function lines_of(text) return vim.split(text or "", "\n", { plain = true }) end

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
      if line ~= "" and vim.fn.strdisplaywidth(line .. " " .. word) > width then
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

local function width(name) return valid(R.wins[name]) and vim.api.nvim_win_get_width(R.wins[name]) or 60 end

local function busy()
  if R.job then return R.job end
  local b = nonil(R.data.busy)
  return b and { started = b.started, text = b.shown or "" } or nil
end

local function empty(text)
  local t = vim.trim(text or "")
  return t == "" or t:lower():match("^not yet%.?$") or t:lower():match("^none%.?$")
end

-- ---------------------------------------------------------------------------
-- Panes
-- ---------------------------------------------------------------------------

local function winbar(name, right)
  if not valid(R.wins[name]) then return end
  local idx = 0
  for i, n in ipairs(ORDER) do if n == name then idx = i end end
  local dot = R.changed[name] and " %#RBChanged#● updated%*" or ""
  vim.wo[R.wins[name]].winbar = " %#RBFaint#" .. idx .. "%* %#RBTitle#" .. TITLES[name] .. "%*" .. dot
    .. "%=%#RBDim#" .. (right or "") .. " "
end

-- The header across the top: the title, the stages (the current one highlighted), the plan, the researcher.
local function statusline()
  if not vim.api.nvim_buf_is_valid(R.bufs.header) then return end
  local d, stage = R.data, R.data.meta.stage or "research"
  local text, hls = " " .. d.title .. "   ", {}
  table.insert(hls, { 1, #text - 3, "RBTitle" })
  local reached = true
  for i, st in ipairs(STAGES) do
    local group = st == stage and "RBStageNow" or (reached and "RBStageDone" or "RBStage")
    if st == stage then reached = false end
    local seg = " " .. st .. " "
    table.insert(hls, { #text, #text + #seg, group })
    text = text .. seg .. (i < #STAGES and " › " or "")
  end
  local plan = nonil(d.plan)
  if plan then
    local seg = "   plan " .. vim.fn.fnamemodify(plan.path, ":~") .. " · " .. plan.done .. "/" .. plan.tickets .. " done · T opens it"
    table.insert(hls, { #text, #text + #seg, "RBDim" })
    text = text .. seg
  end
  local b = busy()
  local right = b and (SPIN[R.frame] .. " the researcher is working · " .. elapsed(b.started)) or "? keys"
  local pad = math.max(2, vim.o.columns - vim.fn.strdisplaywidth(text) - vim.fn.strdisplaywidth(right) - 1)
  table.insert(hls, { #text + pad, #text + pad + #right, b and "RBAgent" or "RBDim" })
  text = text .. string.rep(" ", pad) .. right
  put(R.bufs.header, { text })
  for _, h in ipairs(hls) do mark(R.bufs.header, 0, h[1], h[2], h[3]) end
end

local function render_problem()
  local s, lines = R.data.sections, {}
  local b = busy()
  if empty(s.Problem) and b then
    lines = { "", "  " .. SPIN[R.frame] .. " The researcher is reading up on the idea, online and in your code and notes.",
      "", "  A first draft appears here when it's done; it takes a few minutes.", "",
      "  Idea: " .. (nonil(R.data.meta.idea) or R.data.title) }
  else
    vim.list_extend(lines, lines_of(empty(s.Problem) and "_Not yet._" or s.Problem))
    vim.list_extend(lines, { "", "**Goal**", "" })
    vim.list_extend(lines, lines_of(empty(s.Goal) and "_Not yet._" or s.Goal))
  end
  put(R.bufs.problem, lines)
  local repo = nonil(R.data.meta.repo)
  winbar("problem", repo and ("code " .. repo) or "")
end

local function render_solution()
  local s = R.data.sections.Solution
  put(R.bufs.solution, lines_of(empty(s) and "_Not yet: it takes shape as the questions are answered._" or s))
  winbar("solution", "")
end

local function render_sources()
  local lines, rows = {}, {}
  local groups = { { "external", "Online", "↗", "RBWeb" }, { "internal", "Internal", "⌂", "RBLocal" } }
  local marks = {}
  for _, g in ipairs(groups) do
    local list = vim.tbl_filter(function(x) return x.kind == g[1] end, R.data.sources)
    table.insert(lines, g[2] .. " (" .. #list .. ")")
    table.insert(marks, { #lines - 1, "RBFaint" })
    for _, src in ipairs(list) do
      table.insert(lines, " " .. g[3] .. " " .. src.title)
      rows[#lines] = src
      table.insert(marks, { #lines - 1, g[4], 1, 1 + #g[3] })
    end
    table.insert(lines, "")
  end
  if #R.data.notes > 0 then
    table.insert(lines, "Notes (" .. #R.data.notes .. ") · N to browse")
    table.insert(marks, { #lines - 1, "RBFaint" })
  end
  put(R.bufs.sources, lines)
  R.source_rows = rows
  for _, m in ipairs(marks) do
    if m[3] then mark(R.bufs.sources, m[1], m[3], m[4], m[2]) else mark_line(R.bufs.sources, m[1], m[2]) end
  end
  -- the note on the source under the cursor, under the list
  local src = valid(R.wins.sources) and rows[vim.api.nvim_win_get_cursor(R.wins.sources)[1]]
  if src and src.note ~= "" then
    local foot = { { { "" } } }
    for _, l in ipairs(wrap(src.note, width("sources") - 3)) do table.insert(foot, { { " " .. l, "RBNote" } }) end
    local where = src.url or (src.path and (src.path .. (nonil(src.line) and (":" .. src.line) or "")))
    if where then table.insert(foot, { { " " .. where, "RBFaint" } }) end
    pcall(vim.api.nvim_buf_set_extmark, R.bufs.sources, ns, #lines - 1, 0, { virt_lines = foot })
  end
  winbar("sources", "Enter open · a ask")
end

local function cur_task()
  if not valid(R.wins.tasks) then return nil end
  return R.data.tickets[vim.api.nvim_win_get_cursor(R.wins.tasks)[1]]
end

local function render_tasks()
  local lines = {}
  for i, t in ipairs(R.data.tickets) do
    lines[i] = (STATUS_ICON[t.status] or "○") .. " " .. t.id .. "  " .. t.title
  end
  if #lines == 0 then
    lines = { "No tasks yet.", "", "They're drafted once the open questions are", "settled, or now with D." }
  end
  put(R.bufs.tasks, lines)
  for i, t in ipairs(R.data.tickets) do
    local icon = STATUS_ICON[t.status] or "○"
    mark(R.bufs.tasks, i - 1, #icon + 1, #icon + 1 + #t.id, "RBId")
    if #t.depends > 0 then
      pcall(vim.api.nvim_buf_set_extmark, R.bufs.tasks, ns, i - 1, 0, { virt_text_pos = "right_align",
        virt_text = { { "← " .. table.concat(t.depends, ","), "RBFaint" } } })
    end
  end
  if #R.data.tickets == 0 then
    for i = 1, #lines do mark_line(R.bufs.tasks, i - 1, "RBDim") end
  end
  local roots = #vim.tbl_filter(function(t) return #t.depends == 0 end, R.data.tickets)
  winbar("tasks", #R.data.tickets > 0 and (#R.data.tickets .. " · " .. roots .. " can start") or "D draft")
end

local function render_detail()
  local t = cur_task()
  if not t then
    put(R.bufs.detail, {})
    winbar("detail", "")
    return
  end
  local lines = { "### " .. t.id .. " — " .. t.title, "" }
  for _, l in ipairs(t.body) do table.insert(lines, l) end
  if #t.unblocks > 0 then vim.list_extend(lines, { "", "_Unblocks: " .. table.concat(t.unblocks, ", ") .. "_" }) end
  put(R.bufs.detail, lines)
  winbar("detail", "a ask about it")
end

local function render_questions()
  local q, lines, hl = R.data.questions, {}, {}
  local function add(s, group) table.insert(lines, s); if group then table.insert(hl, { #lines - 1, group }) end end
  local w = width("questions") - 2
  if #q == 0 then
    local stage = R.data.meta.stage
    if busy() and stage == "research" then add("Questions come after the first round of research.", "RBDim")
    elseif #R.data.tickets > 0 then add("No open questions. Sign off with S once the tasks look right.", "RBRec")
    else add("No open questions.", "RBDim") end
  else
    for i, l in ipairs(wrap("❓ " .. q[1].q, w)) do add(l, i == 1 and "RBQuestion" or "RBQuestion") end
    add("")
    for _, l in ipairs(wrap("➡️ " .. q[1].rec, w)) do add(l, "RBRec") end
    add("")
    add("y yes · c answer · a ask about it", "RBDim")
    if #q > 1 then
      add("")
      add("Next (" .. (#q - 1) .. ")", "RBFaint")
      for i = 2, #q do
        for k, l in ipairs(wrap(q[i].q, w - 2)) do add((k == 1 and "· " or "  ") .. l, "RBDim") end
      end
    end
  end
  if #R.data.decisions > 0 then
    add("")
    add("Decided (" .. #R.data.decisions .. ")", "RBFaint")
    for _, dcs in ipairs(R.data.decisions) do
      for k, l in ipairs(wrap(dcs, w - 2)) do add((k == 1 and "✓ " or "  ") .. l) end
    end
  end
  put(R.bufs.questions, lines)
  for _, h in ipairs(hl) do mark_line(R.bufs.questions, h[1], h[2]) end
  winbar("questions", #q > 0 and (#q .. " open · " .. #R.data.decisions .. " decided") or (#R.data.decisions .. " decided"))
end

local function render_chat()
  local lines, hls = {}, {}
  local function add(s, group, len) table.insert(lines, s); if group then table.insert(hls, { #lines - 1, group, len }) end end
  local b = busy()
  if #(R.data.chat or {}) == 0 and not b then
    add("Talk the idea through with the researcher. It answers questions, researches what you ask, and keeps "
      .. "research.md up to date. It asks you one question at a time; y accepts its recommendation.", "RBDim")
    add("")
  end
  for _, e in ipairs(R.data.chat or {}) do
    local label = e.who == "you" and "you ›" or "researcher ›"
    local group = e.who == "you" and "RBYou" or "RBAgent"
    local body = lines_of(e.text)
    if e.who == "you" then
      add(label .. " " .. body[1], group, #label)
      for i = 2, #body do add(body[i]) end
    else
      add(label, group, #label)
      for _, x in ipairs(body) do add(x) end
    end
    add("")
  end
  R.spin_row = nil
  if b then
    local last = (R.data.chat or {})[#(R.data.chat or {})]
    if not (last and last.who == "you" and last.text == b.text) then -- not yet in chat.md
      local body = lines_of(b.text)
      add("you › " .. body[1], "RBYou", 5)
      for i = 2, #body do add(body[i]) end
      add("")
    end
    R.spin_row = #lines
    add(SPIN[R.frame] .. " the researcher is working… " .. elapsed(b.started), "RBAgent")
  end
  put(R.bufs.chat, lines)
  for _, h in ipairs(hls) do
    if h[3] then mark(R.bufs.chat, h[1], 0, h[3], h[2]) else mark_line(R.bufs.chat, h[1], h[2]) end
  end
  if valid(R.wins.chat) and vim.api.nvim_get_current_win() ~= R.wins.chat then
    pcall(vim.api.nvim_win_set_cursor, R.wins.chat, { math.max(1, #lines), 0 })
    pcall(vim.api.nvim_win_call, R.wins.chat, function() vim.cmd("normal! zb") end)
  end
  winbar("chat", b and (SPIN[R.frame] .. " working") or "c message")
end

local function render()
  if not alive(R) then return end
  render_problem()
  render_solution()
  render_sources()
  render_tasks()
  render_detail()
  render_questions()
  render_chat()
  statusline()
end

-- ---------------------------------------------------------------------------
-- Data and actions
-- ---------------------------------------------------------------------------

local function doc_mtime() return vim.fn.getftime(R.dir .. "/research.md") + vim.fn.getftime(R.dir .. "/chat.md") end

local function load(dir)
  local res = vim.system({ python(), SCRIPT, "data", dir }, { text = true }):wait()
  local ok, data = pcall(vim.json.decode, res.stdout or "")
  if res.code ~= 0 or not ok then
    vim.notify("Research: " .. err_of(res), vim.log.levels.ERROR)
    return nil
  end
  return data
end

local function reload(quiet)
  local r = R
  backend({ "data", r.dir }, nil, function(res)
    if not alive(r) then return end
    local ok, data = pcall(vim.json.decode, res.stdout or "")
    if res.code ~= 0 or not ok then
      if not quiet then vim.notify("Research: " .. err_of(res), vim.log.levels.ERROR) end
      return
    end
    r.data, r.mtime = data, doc_mtime()
    render()
  end)
end

local function ask(text, shown)
  local r = R
  if busy() then return vim.notify("The researcher is still working; wait for it.") end
  r.job = { started = os.time(), text = shown or text }
  render_chat()
  render_problem()
  statusline()
  local args = { "ask", r.dir }
  if shown then vim.list_extend(args, { "--shown", shown }) end
  -- detached: a long research run carries on if the board or Neovim closes; chat.md gets the reply
  backend(args, text, function(res)
    if not alive(r) then return end
    r.job = nil
    local ok, out = pcall(vim.json.decode, res.stdout or "")
    if res.code ~= 0 or not ok then
      vim.notify("Researcher: " .. err_of(res), vim.log.levels.ERROR)
    else
      for _, sec in ipairs(out.changed or {}) do
        local pane = PANE_OF[sec]
        if pane and vim.api.nvim_get_current_win() ~= r.wins[pane] then r.changed[pane] = true end
        if sec == "Tickets" and vim.api.nvim_get_current_win() ~= r.wins.detail then r.changed.detail = true end
      end
    end
    reload()
  end, { detach = true })
end

local function focus_input(prefill)
  vim.api.nvim_set_current_win(R.wins.input)
  if prefill then
    local n = vim.api.nvim_buf_line_count(R.bufs.input)
    vim.api.nvim_buf_set_lines(R.bufs.input, n - 1, n, false, { "you › " .. prefill })
  end
  vim.cmd("startinsert!")
end

-- What's under the cursor, as words to start a message with.
local function item_here()
  local w = vim.api.nvim_get_current_win()
  local row = vim.api.nvim_win_get_cursor(w)[1]
  if w == R.wins.tasks or w == R.wins.detail then
    local t = cur_task()
    return t and ("About " .. t.id .. " (" .. t.title .. "): ")
  elseif w == R.wins.sources then
    local src = R.source_rows[row]
    return src and ("About the source \"" .. src.title .. "\": ")
  elseif w == R.wins.questions then
    local q = R.data.questions[1]
    local line = vim.api.nvim_buf_get_lines(R.bufs.questions, row - 1, row, false)[1] or ""
    if line:match("^✓ ") then return "About the decision \"" .. line:sub(5) .. "\": " end
    return q and ("About the question \"" .. q.q .. "\": ")
  elseif w == R.wins.solution then
    local line = vim.trim(vim.api.nvim_buf_get_lines(R.bufs.solution, row - 1, row, false)[1] or "")
    return line ~= "" and ("About \"" .. line:gsub("^[-*] ", "") .. "\": ") or "About the solution: "
  elseif w == R.wins.problem then
    return "About the problem statement: "
  end
end

local function open_source()
  local src = R.source_rows[vim.api.nvim_win_get_cursor(R.wins.sources)[1]]
  if not src then return end
  local target = src.url or src.path
  if not target then return end
  if target:match("^https?://") then return vim.ui.open(target) end
  local path = vim.fn.expand(target)
  if not path:match("^/") then path = R.dir .. "/" .. path end
  if vim.fn.filereadable(path) == 0 and vim.fn.isdirectory(path) == 0 then
    return vim.notify("Not found: " .. path, vim.log.levels.WARN)
  end
  vim.cmd("tabnew " .. vim.fn.fnameescape(path))
  if nonil(src.line) then pcall(vim.api.nvim_win_set_cursor, 0, { src.line, 0 }); vim.cmd("normal! zz") end
  vim.bo.readonly = true
  vim.keymap.set("n", "q", "<cmd>tabclose<CR>", { buffer = 0, nowait = true, silent = true, desc = "Back to the research" })
end

local function accept()
  local q = R.data.questions[1]
  if not q then return vim.notify("No open question to answer.") end
  ask("Yes: I accept your recommendation for \"" .. q.q .. "\" (" .. q.rec .. ").", "yes ➡️ " .. q.rec)
end

local function research_more()
  vim.ui.input({ prompt = "Research further: " }, function(topic)
    if not topic or vim.trim(topic) == "" then return end
    ask("Research this further, online and internally: " .. topic .. ". Add the sources that matter, update "
      .. "research.md where it changes things, and tell me in a few lines what you found and what it means for "
      .. "the plan.", "Research further: " .. topic)
  end)
end

local function draft()
  local msg = "Draft the tickets now, following the ticket-plan rules in your skill (or redo them if they no longer fit "
    .. "the decisions). Keep each one reviewable on its own, with only real dependencies. Set the stage to "
    .. (#R.data.questions > 0 and "drafting" or "ready") .. ", run the check, and summarise the tasks in three lines."
  if #R.data.questions > 0 then
    msg = msg .. " There are still open questions: assume your recommended answers (record them as Assumption: in "
      .. "Decisions) and say which tickets depend on them."
  end
  ask(msg, "Draft the tickets.")
end

local function open_plan()
  local plan = nonil(R.data.plan)
  if not plan then return vim.notify("Not signed off yet: S writes the plan.") end
  local ok, tb = pcall(require, "ticket_board")
  if not ok or not tb.open_plan then return vim.cmd("tabnew " .. vim.fn.fnameescape(plan.path)) end
  tb.open_plan(plan.path)
end

local function signoff(force)
  local r = R
  if busy() then return vim.notify("The researcher is still working; sign off when it's done.") end
  local args = { "signoff", r.dir }
  if force then table.insert(args, "--force") end
  backend(args, nil, function(res)
    if not alive(r) then return end
    local ok, out = pcall(vim.json.decode, res.stdout or "")
    if res.code ~= 0 or not ok then
      return vim.notify(err_of(res), vim.log.levels.ERROR)
    end
    if out.needs_force then
      vim.ui.select({ "Keep grilling", "Sign off anyway" }, {
        prompt = out.questions .. " open question(s) left, starting with: " .. out.first,
      }, function(choice) if choice == "Sign off anyway" then signoff(true) end end)
      return
    end
    reload()
    local plan = vim.fn.fnamemodify(out.plan, ":~")
    vim.ui.select({ "Open it on the ticket board", "Stay here" }, {
      prompt = "Signed off: " .. plan .. " (" .. out.tickets .. " tickets)",
    }, function(choice)
      if choice == "Open it on the ticket board" then
        local okb, tb = pcall(require, "ticket_board")
        if okb and tb.open_plan then tb.open_plan(out.plan) end
      end
    end)
  end)
end

local function notes()
  local dir = R.dir .. "/notes"
  local ok, builtin = pcall(require, "telescope.builtin")
  if ok then return builtin.find_files({ cwd = dir, prompt_title = "Researcher's notes" }) end
  vim.cmd("tabnew " .. vim.fn.fnameescape(dir))
end

local function zoom()
  local w = vim.api.nvim_get_current_win()
  if R.zoom and valid(R.zoom) then return vim.api.nvim_win_close(R.zoom, true) end
  local name
  for n, win in pairs(R.wins) do if win == w then name = n end end
  if not name or name == "input" then return end
  local cols, rows = vim.o.columns, vim.o.lines
  R.zoom = vim.api.nvim_open_win(R.bufs[name], true, { relative = "editor", row = 1, col = math.floor(cols * 0.08),
    width = math.floor(cols * 0.84), height = rows - 5, border = "rounded", title = " " .. TITLES[name] .. " ",
    title_pos = "center", footer = " z / q close ", footer_pos = "right" })
  win_opts(R.zoom, { wrap = true, cursorline = name == "tasks" or name == "sources" })
  local zw = R.zoom
  for _, lhs in ipairs({ "z", "q", "<Esc>" }) do
    vim.keymap.set("n", lhs, function() if valid(zw) then vim.api.nvim_win_close(zw, true) end end,
      { buffer = R.bufs[name], nowait = true, silent = true })
  end
  vim.api.nvim_create_autocmd("WinClosed", { pattern = tostring(zw), once = true, callback = function()
    vim.schedule(function() if alive(R) then R.zoom = nil; M._keys() end end) -- restore the pane's own keys
  end })
end

local function help()
  local text = {
    " c  message the researcher          y  yes: accept the recommended answer",
    " a  ask about what's under the cursor (task, source, question, decision)",
    " R  research something further       D  draft or redo the tasks now",
    " S  sign off: write the plan          T  open the plan on the ticket board",
    " Enter  open a source · task details  z  zoom the pane      1-7  jump to a pane",
    " e  edit research.md   N  notes   p  another research   r  reload   q  close",
  }
  local buf = vim.api.nvim_create_buf(false, true)
  vim.api.nvim_buf_set_lines(buf, 0, -1, false, text)
  vim.bo[buf].bufhidden = "wipe"
  local w = 0
  for _, l in ipairs(text) do w = math.max(w, vim.fn.strdisplaywidth(l)) end
  local win = vim.api.nvim_open_win(buf, true, { relative = "editor", row = math.floor((vim.o.lines - #text) / 2),
    col = math.floor((vim.o.columns - w) / 2), width = w + 1, height = #text, border = "rounded", title = " Keys ",
    title_pos = "center" })
  for _, lhs in ipairs({ "q", "<Esc>", "?" }) do
    vim.keymap.set("n", lhs, function() pcall(vim.api.nvim_win_close, win, true) end, { buffer = buf, nowait = true })
  end
end

-- ---------------------------------------------------------------------------
-- Board
-- ---------------------------------------------------------------------------

local function close()
  if R then R.closed = true end
  if R and R.timer then pcall(function() R.timer:stop(); R.timer:close() end) end
  if R and vim.api.nvim_tabpage_is_valid(R.tab) then
    vim.api.nvim_set_current_tabpage(R.tab)
    if #vim.api.nvim_list_tabpages() > 1 then vim.cmd("tabclose") else vim.cmd("enew") end
  end
  R = nil
end

local function go(name)
  if not valid(R.wins[name]) then return end
  vim.cmd("stopinsert")
  vim.api.nvim_set_current_win(R.wins[name])
  if name == "input" then vim.cmd("startinsert!") end
end

local function cycle(dir)
  local w, names = vim.api.nvim_get_current_win(), {}
  for _, name in ipairs(ORDER) do if valid(R.wins[name]) then table.insert(names, name) end end
  local i = 1
  for k, name in ipairs(names) do if R.wins[name] == w then i = k end end
  go(names[(i - 1 + dir) % #names + 1])
end

function M._keys()
  local function map(names, lhs, fn, mode)
    for _, name in ipairs(names) do
      vim.keymap.set(mode or "n", lhs, fn, { buffer = R.bufs[name], nowait = true, silent = true })
    end
  end
  local panes = { "problem", "solution", "sources", "tasks", "detail", "questions", "chat" }
  map(panes, "q", close)
  map(panes, "<Tab>", function() cycle(1) end)
  map(panes, "<S-Tab>", function() cycle(-1) end)
  for i = 1, 7 do map(panes, tostring(i), function() go(ORDER[i]) end) end
  map(panes, "c", function() focus_input() end)
  map(panes, "a", function() focus_input(item_here()) end)
  map(panes, "y", accept)
  map(panes, "R", research_more)
  map(panes, "D", draft)
  map(panes, "S", function() signoff(false) end)
  map(panes, "T", open_plan)
  map(panes, "z", zoom)
  map(panes, "?", help)
  map(panes, "N", notes)
  map(panes, "r", function() reload() end)
  map(panes, "p", function() close(); M.open() end)
  map(panes, "e", function() vim.cmd("tabnew " .. vim.fn.fnameescape(R.dir .. "/research.md")) end)
  map({ "sources" }, "<CR>", open_source)
  map({ "tasks" }, "<CR>", function() go("detail") end)
  map({ "questions" }, "<CR>", function() focus_input() end)
  map({ "input" }, "<Tab>", function() cycle(1) end, { "n", "i" })
  map({ "input" }, "<S-Tab>", function() cycle(-1) end, { "n", "i" })
  map({ "input" }, "<Esc>", function() vim.cmd("stopinsert"); go("questions") end, { "n", "i" })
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
    end)
  end)
  return buf
end

local function open_research(dir, first_message)
  local data = load(dir)
  if not data then return end
  vim.cmd("tabnew")
  R = { tab = vim.api.nvim_get_current_tabpage(), dir = dir, data = data, bufs = {}, wins = {}, changed = {},
    frame = 1, source_rows = {} }
  R.mtime = doc_mtime()
  local r, bufs, wins = R, R.bufs, R.wins
  bufs.problem = scratch("research://problem", "markdown")
  bufs.solution = scratch("research://solution", "markdown")
  bufs.sources = scratch("research://sources")
  bufs.tasks = scratch("research://tasks")
  bufs.detail = scratch("research://task", "markdown")
  bufs.questions = scratch("research://question", "markdown")
  bufs.chat = scratch("research://researcher", "markdown")
  bufs.input = prompt_buf("research://input", "you › ", function(text) ask(text) end)
  bufs.header = scratch("research://header")

  local empty_buf = vim.api.nvim_get_current_buf()
  local function split(cmd, name)
    vim.cmd(cmd)
    wins[name] = vim.api.nvim_get_current_win()
    vim.api.nvim_win_set_buf(wins[name], bufs[name])
  end
  wins.problem = vim.api.nvim_get_current_win()
  vim.api.nvim_win_set_buf(wins.problem, bufs.problem)
  pcall(vim.api.nvim_buf_delete, empty_buf, { force = true })
  split("rightbelow vsplit", "tasks")
  split("rightbelow vsplit", "questions")
  split("rightbelow split", "chat")
  split("rightbelow split", "input")
  vim.api.nvim_set_current_win(wins.tasks)
  split("rightbelow split", "detail")
  vim.api.nvim_set_current_win(wins.problem)
  split("rightbelow split", "solution")
  split("rightbelow split", "sources")
  split("topleft split", "header") -- across the whole width

  local cols, total = vim.o.columns, vim.o.lines - vim.o.cmdheight - 2
  vim.api.nvim_win_set_width(wins.problem, math.max(40, math.floor(cols * 0.33)))
  vim.api.nvim_win_set_width(wins.questions, math.max(44, math.floor(cols * 0.32)))
  vim.api.nvim_win_set_height(wins.problem, math.max(6, math.floor(total * 0.30)))
  vim.api.nvim_win_set_height(wins.solution, math.max(6, math.floor(total * 0.34)))
  vim.api.nvim_win_set_height(wins.tasks, math.max(6, math.floor(total * 0.38)))
  vim.api.nvim_win_set_height(wins.questions, math.max(8, math.floor(total * 0.30)))
  vim.api.nvim_win_set_height(wins.input, 3)
  vim.api.nvim_win_set_height(wins.header, 1)
  win_opts(wins.header, { wrap = false, fixh = true })
  vim.wo[wins.header].winbar = ""
  for _, name in ipairs({ "problem", "solution", "detail", "questions", "chat" }) do win_opts(wins[name], {}) end
  win_opts(wins.sources, { cursorline = true, wrap = false })
  win_opts(wins.tasks, { cursorline = true, wrap = false })
  win_opts(wins.input, { fixh = true })
  vim.wo[wins.input].winbar = "%#RBDim# Enter send · Esc back · Tab next pane "

  M._keys()
  render()
  vim.api.nvim_set_current_win(wins.questions)

  vim.api.nvim_create_autocmd("CursorMoved", { buffer = bufs.tasks, callback = function()
    if alive(r) then render_detail() end
  end })
  vim.api.nvim_create_autocmd("CursorMoved", { buffer = bufs.sources, callback = function()
    if alive(r) then render_sources() end
  end })
  local saved = vim.o.laststatus
  vim.o.laststatus = 3
  local grp = vim.api.nvim_create_augroup("research_board", { clear = true })
  vim.api.nvim_create_autocmd("WinEnter", { group = grp, callback = function()
    if not alive(r) then return end
    local w = vim.api.nvim_get_current_win()
    if w == r.wins.header then return vim.schedule(function() if valid(r.wins.questions) then vim.api.nvim_set_current_win(r.wins.questions) end end) end
    for name, win in pairs(r.wins) do
      if win == w and r.changed[name] then
        r.changed[name] = nil
        winbar(name, "")
        render()
      end
    end
  end })
  vim.api.nvim_create_autocmd("TabLeave", { group = grp, callback = function()
    if alive(r) and vim.api.nvim_get_current_tabpage() == r.tab then vim.o.laststatus = saved end
  end })
  vim.api.nvim_create_autocmd("TabEnter", { group = grp, callback = function()
    if alive(r) and vim.api.nvim_get_current_tabpage() == r.tab then
      vim.o.laststatus = 3
      if doc_mtime() ~= r.mtime then reload(true) end
    end
  end })
  vim.api.nvim_create_autocmd("TabClosed", { group = grp, callback = function()
    if not vim.api.nvim_tabpage_is_valid(r.tab) then
      vim.o.laststatus = saved
      r.closed = true
      if r.timer then pcall(function() r.timer:stop(); r.timer:close() end) end
      if R == r then R = nil end
    end
  end })
  local ticks = 0
  R.timer = vim.uv.new_timer()
  R.timer:start(120, 120, vim.schedule_wrap(function()
    if not alive(r) then return end
    ticks = ticks + 1
    local b = busy()
    if b then
      r.frame = r.frame % #SPIN + 1
      if r.spin_row and vim.api.nvim_buf_is_valid(r.bufs.chat) then
        vim.bo[r.bufs.chat].modifiable = true
        pcall(vim.api.nvim_buf_set_lines, r.bufs.chat, r.spin_row, r.spin_row + 1, false,
          { SPIN[r.frame] .. " the researcher is working… " .. elapsed(b.started) })
        vim.bo[r.bufs.chat].modifiable = false
      end
      if ticks % 4 == 0 then statusline(); winbar("chat", SPIN[r.frame] .. " working") end
      if ticks % 4 == 0 and empty(r.data.sections.Problem) then render_problem() end
    end
    -- the researcher writes research.md as it goes: show it; and notice a run started elsewhere ending
    if ticks % 25 == 0 and (doc_mtime() ~= r.mtime or (b and not r.job)) then reload(true) end
  end))
  if first_message then ask(first_message, "Research this idea: " .. (nonil(data.meta.idea) or data.title)) end
end

local function new_research()
  vim.ui.input({ prompt = "New research, a short title: " }, function(title)
    if not title or vim.trim(title) == "" then return end
    vim.ui.input({ prompt = "The idea, in a sentence or two (what and why): " }, function(idea)
      idea = vim.trim(idea or "")
      local res = vim.system({ python(), SCRIPT, "new", title, "--idea", idea ~= "" and idea or title, "--json" },
        { text = true }):wait()
      local ok, out = pcall(vim.json.decode, res.stdout or "")
      if res.code ~= 0 or not ok then return vim.notify("Research: " .. err_of(res), vim.log.levels.ERROR) end
      open_research(out.dir, "Start the research on this idea: " .. (idea ~= "" and idea or title) .. "\n\nFollow your "
        .. "skill: research it thoroughly, online and internally, write the first draft of research.md (Problem, "
        .. "Goal, Solution, sources, and the open questions as a design tree), set the stage to grilling, then ask "
        .. "me the first question.")
    end)
  end)
end

-- Pick a research from ~/notes/research (or start a new one), then open the board on it.
function M.open()
  set_hl()
  if R and alive(R) then return vim.api.nvim_set_current_tabpage(R.tab) end
  local res = vim.system({ python(), SCRIPT, "list" }, { text = true }):wait()
  local ok, found = pcall(vim.json.decode, res.stdout or "")
  if res.code ~= 0 or not ok then return vim.notify("Research: " .. err_of(res), vim.log.levels.ERROR) end
  if #found.research == 0 then return new_research() end
  local NEW = { new = true, title = "＋ New research…" }
  local items = vim.list_extend(vim.list_extend({}, found.research), { NEW }) -- the latest research is selected
  local function label(x)
    if x.new then return x.title end
    local extra = x.stage == "signed off" and "plan " .. vim.fn.fnamemodify(nonil(x.plan) or "", ":t")
      or (x.questions > 0 and (x.questions .. " open questions") or (x.tickets .. " tasks"))
    return string.format("%s  ·  %s  ·  %s  ·  %s", x.title, x.stage, extra, ago(x.mtime))
  end
  local function pick(x)
    if not x then return end
    if x.new then new_research() else open_research(x.dir) end
  end
  if not pcall(require, "telescope") then
    return vim.ui.select(items, { prompt = "Research (" .. vim.fn.fnamemodify(found.dir, ":~") .. ")", format_item = label }, pick)
  end
  local pickers, finders = require("telescope.pickers"), require("telescope.finders")
  local conf, actions = require("telescope.config").values, require("telescope.actions")
  local action_state = require("telescope.actions.state")
  pickers.new({}, {
    prompt_title = "Research (" .. vim.fn.fnamemodify(found.dir, ":~") .. ")",
    finder = finders.new_table({
      results = items,
      entry_maker = function(x)
        return { value = x, display = label(x), ordinal = x.new and "new" or (x.title .. " " .. (nonil(x.idea) or "")) }
      end,
    }),
    sorter = conf.generic_sorter({}),
    previewer = require("telescope.previewers").new_buffer_previewer({
      title = "research.md",
      define_preview = function(self, entry)
        if entry.value.new then
          vim.api.nvim_buf_set_lines(self.state.bufnr, 0, -1, false, { "Start a new research:", "",
            "1. Give it a short title and the idea in a sentence or two.",
            "2. The researcher reads up on it, online and in your code, notes, plans and past learnings.",
            "3. It grills you one question at a time (y accepts its recommendation).",
            "4. Sign off with S: it becomes a plan in ~/notes/plans for the ticket board." })
        else
          conf.buffer_previewer_maker(entry.value.path, self.state.bufnr, { bufname = self.state.bufname })
        end
      end,
    }),
    attach_mappings = function(bufnr)
      actions.select_default:replace(function()
        local entry = action_state.get_selected_entry()
        actions.close(bufnr)
        if entry then vim.schedule(function() pick(entry.value) end) end
      end)
      return true
    end,
  }):find()
end

return M
