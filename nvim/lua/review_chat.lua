-- Review chat, opened from lazygit (X → T) by review.py, which writes a session JSON and runs
--   nvim -c "lua require('review_chat').open('<session.json>')"
--
-- Layout: the file under review on top (the commit's version, changed lines marked), the thread
-- of the line under the cursor in the middle, a one-line input at the bottom. Like a GitHub
-- review, every line has its own thread: moving the cursor switches the thread shown, and a
-- question goes to the thread of the line it's asked on. Lines with a thread are marked ●.
--
--   Tab          switch between the code and the input
--   ]t / [t      next / previous line with a thread
--   ]h / [h      next / previous changed line
--   c            leave a REVIEW comment on the cursor line (it joins that line's thread)
--   R            show the worktree's latest version of the file. This also happens by itself
--                whenever the file changes in the worktree (agent edits or commits): bright yellow
--                marks the latest change, dim yellow earlier changes since the reviewed commit
--   L            open this ticket's review log (~/notes/reviews/<repo>/<ticket>.md)
--   Enter        send (input)
--   q            back to lazygit (code or thread pane, or the input in normal mode)

local M = {}
local S -- session from review.py
local ui = {}
local ns = vim.api.nvim_create_namespace("review_chat")
local ns_hist = vim.api.nvim_create_namespace("review_chat_threads")
local SPIN = { "⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏" }

local function set_hl()
  vim.api.nvim_set_hl(0, "ReviewChatYou", { fg = "#7aa2f7", bold = true })
  vim.api.nvim_set_hl(0, "ReviewChatAgent", { fg = "#73daca", bold = true })
  vim.api.nvim_set_hl(0, "ReviewChatDim", { fg = "#565f89", italic = true })
  vim.api.nvim_set_hl(0, "ReviewChatErr", { fg = "#f7768e" })
  vim.api.nvim_set_hl(0, "ReviewChatComment", { fg = "#ff9e64", italic = true })
  vim.api.nvim_set_hl(0, "ReviewChatAdd", { fg = "#9ece6a" })
  vim.api.nvim_set_hl(0, "ReviewChatDel", { fg = "#f7768e" })
  vim.api.nvim_set_hl(0, "ReviewChatPast", { fg = "#bb9af7" })
  vim.api.nvim_set_hl(0, "ReviewChatFix", { fg = "#e0af68", bold = true })
  vim.api.nvim_set_hl(0, "ReviewChatFixOld", { fg = "#7d6a45" })
end

local function scratch(name)
  local buf = vim.api.nvim_create_buf(false, true)
  vim.bo[buf].bufhidden = "wipe"
  pcall(vim.api.nvim_buf_set_name, buf, name)
  return buf
end

local function esc(s) return (s:gsub("%%", "%%%%")) end

local function has_commit() return S.commit and S.commit ~= vim.NIL end

-- The commit questions/comments refer to: none once the pane shows the worktree's latest version.
local function cur_commit()
  if S.view == "latest" or not has_commit() then return nil end
  return S.commit
end

local refresh -- defined with the layout code

-- ---------------------------------------------------------------------------
-- Thread pane
-- ---------------------------------------------------------------------------

local function log_set(from, to, lines)
  vim.bo[ui.log].modifiable = true
  vim.api.nvim_buf_set_lines(ui.log, from, to, false, lines)
  vim.bo[ui.log].modifiable = false
  if vim.api.nvim_win_is_valid(ui.logwin) then
    vim.api.nvim_win_set_cursor(ui.logwin, { vim.api.nvim_buf_line_count(ui.log), 0 })
  end
  return from
end

local function log_append(lines, group)
  local n = vim.api.nvim_buf_line_count(ui.log)
  local empty = n == 1 and vim.api.nvim_buf_get_lines(ui.log, 0, 1, false)[1] == ""
  local start = log_set(empty and 0 or n, empty and 1 or n, lines)
  if group then
    for i = 0, #lines - 1 do
      vim.api.nvim_buf_set_extmark(ui.log, ns, start + i, 0, { end_row = start + i + 1, hl_group = group })
    end
  end
  return start
end

local function show_question(q)
  local row = log_append({ "you › " .. q })
  vim.api.nvim_buf_set_extmark(ui.log, ns, row, 0, { end_col = #"you ›", hl_group = "ReviewChatYou" })
end

local function show_answer(a, kind)
  kind = (kind and kind ~= vim.NIL) and kind or S.agent_kind
  local lines = { kind .. " ›" }
  vim.list_extend(lines, vim.split(a, "\n", { plain = true }))
  table.insert(lines, "")
  local row = log_append(lines)
  vim.api.nvim_buf_set_extmark(ui.log, ns, row, 0, { end_col = #kind + #" ›", hl_group = "ReviewChatAgent" })
end

local function thread_bar()
  local list = ui.hist[ui.line] or {}
  local n = #list + ((ui.pending and ui.pending.line == ui.line) and 1 or 0)
  local who = S.agent and (S.agent_kind .. " " .. S.agent) or "no agent"
  local count = n == 0 and "no thread yet" or (n .. (n == 1 and " entry" or " entries"))
  local busy = ""
  if ui.pending and ui.pending.line ~= ui.line then
    busy = "  ·  %#ReviewChatFix#" .. S.agent_kind .. " is answering on line " .. ui.pending.line .. "%*"
  end
  vim.wo[ui.logwin].winbar = " %#ReviewChatPast#● line " .. ui.line .. "%* · " .. count .. busy
    .. "%=%#ReviewChatDim#" .. esc(who .. " · " .. S.branch) .. " "
end

-- Show the thread of the cursor line.
local function render_thread()
  local line = ui.line
  ui.shown = line
  vim.api.nvim_buf_clear_namespace(ui.log, ns, 0, -1)
  log_set(0, -1, { "" })
  local code = vim.trim(S.content[line] or "")
  if code ~= "" then
    log_append({ "  " .. code, "" }, "ReviewChatDim")
  end
  local list = ui.hist[line] or {}
  local last_day
  for _, e in ipairs(list) do
    local day = os.date("%Y-%m-%d", math.floor(e.ts or os.time()))
    if day ~= last_day then
      log_append({ day }, "ReviewChatDim")
      last_day = day
    end
    if e.outdated then
      log_append({ "outdated · was on: " .. vim.trim(e.code or ""), "" }, "ReviewChatDim")
    end
    if e.kind == "comment" then
      log_append({ "REVIEW comment: " .. (e.text or ""), "" }, "ReviewChatComment")
    else
      show_question(e.q or "")
      show_answer(e.a or "", e.agent_kind)
    end
  end
  if ui.errors[line] then
    log_append({ "⚠ " .. ui.errors[line], "" }, "ReviewChatErr")
  end
  if ui.pending and ui.pending.line == line then
    show_question(ui.pending.text)
    ui.pending.row = log_append({ S.agent_kind .. " is thinking…" }, "ReviewChatDim")
  elseif #list == 0 and not ui.errors[line] then
    if S.agent then
      log_append({ "No thread on this line yet. Press Tab and ask " .. S.agent_kind .. " about it,",
        "or c to leave a REVIEW comment. ]t / [t jump between lines that have threads." }, "ReviewChatDim")
    else
      log_append({ "No agent is running in this worktree. Press c to leave a REVIEW comment." }, "ReviewChatDim")
    end
  end
  thread_bar()
end

-- ---------------------------------------------------------------------------
-- Threads (from the review log, plus this session)
-- ---------------------------------------------------------------------------

local function hist_add(e)
  if ui.code then e.line = math.max(1, math.min(e.line, vim.api.nvim_buf_line_count(ui.code))) end
  ui.hist[e.line] = ui.hist[e.line] or {}
  table.insert(ui.hist[e.line], e)
  if ui.code and #ui.hist[e.line] == 1 then
    vim.api.nvim_buf_set_extmark(ui.code, ns_hist, e.line - 1, 0, {
      sign_text = "●", sign_hl_group = "ReviewChatPast", priority = 5 })
  end
end

local function jump_thread(dir)
  local cur = vim.api.nvim_win_get_cursor(ui.codewin)[1]
  local lines = vim.tbl_keys(ui.hist)
  table.sort(lines)
  local target
  for _, n in ipairs(lines) do
    if dir > 0 and n > cur and not target then target = n end
    if dir < 0 and n < cur then target = n end
  end
  if not target then
    vim.notify(#lines == 0 and "No threads in this file yet." or "No more threads that way.")
    return
  end
  vim.api.nvim_win_set_cursor(ui.codewin, { target, 0 })
  vim.cmd("normal! zz")
end

local function open_log()
  if not S.log or vim.fn.filereadable(S.log) == 0 then
    vim.notify("No review log for this ticket yet. It starts with your first question or comment.")
    return
  end
  vim.cmd("tabnew " .. vim.fn.fnameescape(S.log))
  vim.bo.readonly, vim.bo.modifiable = true, false
  vim.cmd("normal! G")
  vim.keymap.set("n", "q", "<cmd>tabclose<cr>", { buffer = 0, nowait = true, silent = true })
  vim.wo.winbar = esc(" " .. vim.fn.fnamemodify(S.log, ":~")) .. "%=%#ReviewChatDim#q back to the chat "
end

-- ---------------------------------------------------------------------------
-- Cursor line, bars, navigation
-- ---------------------------------------------------------------------------

local function input_bar()
  vim.wo[ui.inwin].winbar = esc(" asking about line " .. ui.line)
    .. "%=%#ReviewChatDim#Enter send · Tab code · Esc q quit "
end

local function on_line(line)
  ui.line = line
  input_bar()
  if ui.shown ~= line then render_thread() end
end

local function changed_lines()
  local set, out = {}, {}
  for _, n in ipairs(S.added) do set[n] = true end
  for _, n in ipairs(S.removed) do set[n] = true end
  for n in pairs(set) do table.insert(out, n) end
  table.sort(out)
  return out
end

local function jump_change(dir)
  local set, starts = {}, {}
  for _, n in ipairs(changed_lines()) do set[n] = true end
  for _, n in ipairs(changed_lines()) do
    if not set[n - 1] then table.insert(starts, n) end
  end
  local cur = vim.api.nvim_win_get_cursor(ui.codewin)[1]
  local target
  for _, n in ipairs(starts) do
    if dir > 0 and n > cur and not target then target = n end
    if dir < 0 and n < cur then target = n end
  end
  if target then
    vim.api.nvim_win_set_cursor(ui.codewin, { math.min(target, vim.api.nvim_buf_line_count(ui.code)), 0 })
    vim.cmd("normal! zz")
  end
end

local function focus_input()
  vim.api.nvim_set_current_win(ui.inwin)
  vim.cmd("startinsert!")
end

local function focus_code()
  vim.cmd("stopinsert")
  vim.api.nvim_set_current_win(ui.codewin)
end

local function quit()
  if ui.pending then
    local ok = vim.fn.confirm(S.agent_kind .. " is still answering (its reply will stay in its pane). Leave anyway?",
      "&Leave\n&Stay", 2)
    if ok ~= 1 then return end
    pcall(function() ui.job:kill(15) end)
  end
  ui.quitting = true
  vim.cmd("qa!")
end

-- ---------------------------------------------------------------------------
-- Sending and commenting
-- ---------------------------------------------------------------------------

local function send(text)
  text = vim.trim(text or "")
  if text == "" then return end
  if not S.agent then
    vim.notify("No agent is running in this worktree. Use c on a line to leave a REVIEW comment.", vim.log.levels.WARN)
    return
  end
  if ui.pending then
    vim.notify(S.agent_kind .. " is still answering on line " .. ui.pending.line .. ".", vim.log.levels.WARN)
    return
  end
  local line = ui.line
  local mode = "follow"
  if not ui.sent_any and #S.turns == 0 then
    mode = "first"
  elseif line ~= ui.last_line then
    mode = "moved"
  end
  ui.errors[line] = nil
  ui.pending = { line = line, text = text, started = vim.uv.now() }
  render_thread()

  local frame = 0
  ui.timer = vim.uv.new_timer()
  ui.timer:start(0, 120, vim.schedule_wrap(function()
    local p = ui.pending
    if not p or ui.shown ~= p.line or not p.row then return end
    frame = frame % #SPIN + 1
    local secs = math.floor((vim.uv.now() - p.started) / 1000)
    log_set(p.row, p.row + 1, { SPIN[frame] .. " " .. S.agent_kind .. " is thinking… " .. secs .. "s" })
    vim.api.nvim_buf_set_extmark(ui.log, ns, p.row, 0, { end_row = p.row + 1, hl_group = "ReviewChatDim" })
  end))

  local cmd = { S.python, S.script, "send", "--agent=" .. S.agent, "--file=" .. S.file,
    "--line=" .. line, "--mode=" .. mode }
  if cur_commit() then table.insert(cmd, "--commit=" .. cur_commit()) end
  ui.job = vim.system(cmd, { stdin = text, text = true, cwd = S.repo }, function(res)
    vim.schedule(function()
      ui.pending = nil
      if ui.timer then ui.timer:stop(); ui.timer:close(); ui.timer = nil end
      if res.code == 0 then
        ui.sent_any, ui.last_line = true, line
        hist_add({ line = line, ts = os.time(), kind = "chat", q = text, a = vim.trim(res.stdout),
          agent_kind = S.agent_kind })
        if ui.line ~= line then
          vim.notify(S.agent_kind .. " answered on line " .. line .. " ([t / ]t to get there).")
        end
        refresh(true)
      else
        ui.errors[line] = vim.trim(res.stderr ~= "" and res.stderr or res.stdout)
      end
      ui.shown = nil
      render_thread()
    end)
  end)
end

local function comment()
  local line = vim.api.nvim_win_get_cursor(ui.codewin)[1]
  vim.ui.input({ prompt = "REVIEW comment on line " .. line .. ": " }, function(text)
    text = vim.trim(text or "")
    if text == "" then return end
    ui.own_write = true -- our REVIEW comment isn't the agent's change: no notice for it
    vim.defer_fn(function() ui.own_write = false end, 2500)
    local cmd = { S.python, S.script, "add", S.file .. ":" .. line, text }
    if cur_commit() then vim.list_extend(cmd, { "--commit", cur_commit() }) end
    vim.system(cmd, { text = true, cwd = S.repo }, function(res)
      vim.schedule(function()
        if res.code == 0 then
          vim.api.nvim_buf_set_extmark(ui.code, ns, line - 1, 0, {
            virt_lines = { { { "REVIEW: " .. text, "ReviewChatComment" } } }, virt_lines_above = true })
          hist_add({ line = line, ts = os.time(), kind = "comment", text = text })
          if ui.line == line then ui.shown = nil; render_thread() end
          vim.notify(vim.trim(res.stdout))
        else
          vim.notify(vim.trim(res.stderr), vim.log.levels.ERROR)
        end
      end)
    end)
  end)
end

-- ---------------------------------------------------------------------------
-- Code pane
-- ---------------------------------------------------------------------------

-- Refresh whenever the file changes in the worktree (agent edits, commits, checkouts).
local function watch()
  local abs = vim.fs.joinpath(S.repo, S.file)
  local dir, name = vim.fs.dirname(abs), vim.fs.basename(abs)
  ui.watcher = vim.uv.new_fs_event()
  ui.debounce = vim.uv.new_timer()
  local ok = pcall(function()
    ui.watcher:start(dir, {}, function(err, fname)
      if err or (fname and fname ~= name) then return end
      ui.debounce:stop()
      ui.debounce:start(600, 0, vim.schedule_wrap(function()
        if ui.pending then return end -- refreshed when the answer arrives
        refresh(true)
      end))
    end)
  end)
  if not ok then ui.watcher = nil end
end

local function code_bar()
  local what
  if S.view == "latest" then
    local sha = has_commit() and S.commit:sub(1, 7) or "HEAD"
    what = "latest · %#ReviewChatFix#▎new%* %#ReviewChatFixOld#▎since " .. sha .. "%*"
  else
    what = esc((S.commit_label ~= vim.NIL and S.commit_label) or "uncommitted changes")
    if S.changed_since then what = what .. " · %#ReviewChatFix#changed since (R)%*" end
  end
  vim.wo[ui.codewin].winbar = " " .. esc(S.file) .. " · " .. what
    .. "%=%#ReviewChatDim#Tab chat · ]t threads · ]h changes · c comment · R latest · L log · q quit "
end

-- Fill the code pane. With `recent` (a set of line numbers, or {} ), the marks are the worktree's
-- changes since the commit: bright yellow for `recent` (the latest change), dim for the rest.
local function set_code(content, added, removed, history, recent)
  vim.bo[ui.code].modifiable = true
  vim.api.nvim_buf_set_lines(ui.code, 0, -1, false, content)
  vim.bo[ui.code].modifiable = false
  vim.api.nvim_buf_clear_namespace(ui.code, ns, 0, -1)
  vim.api.nvim_buf_clear_namespace(ui.code, ns_hist, 0, -1)
  S.content, S.added, S.removed = content, added, removed
  local last = math.max(1, #content)
  local is_added = {}
  for _, n in ipairs(added) do
    is_added[n] = true
    local hl = not recent and "ReviewChatAdd" or (recent[n] and "ReviewChatFix" or "ReviewChatFixOld")
    vim.api.nvim_buf_set_extmark(ui.code, ns, math.min(n, last) - 1, 0, { sign_text = "▎", sign_hl_group = hl })
  end
  for _, n in ipairs(removed) do
    if not is_added[n] then -- the line's add mark already says it changed
      vim.api.nvim_buf_set_extmark(ui.code, ns, math.min(n, last) - 1, 0,
        { sign_text = "▁", sign_hl_group = "ReviewChatDel" })
    end
  end
  -- latest-change lines the cumulative diff doesn't cover (e.g. a line reverted to the original)
  for n in pairs(recent or {}) do
    if not is_added[n] and n <= last then
      vim.api.nvim_buf_set_extmark(ui.code, ns, n - 1, 0, { sign_text = "▎", sign_hl_group = "ReviewChatFix" })
    end
  end
  ui.hist = {}
  for _, e in ipairs(history or {}) do hist_add(e) end
end

-- Lines of `new` that differ from `old` (what changed in this update).
local function recent_lines(old, new)
  local set, count = {}, 0
  local a = table.concat(old, "\n") .. "\n"
  local b = table.concat(new, "\n") .. "\n"
  for _, h in ipairs(vim.diff(a, b, { result_type = "indices" })) do
    local sb, cb = h[3], h[4]
    if cb == 0 then
      set[math.max(1, sb)] = true -- lines deleted after sb
      count = count + 1
    else
      for n = sb, sb + cb - 1 do set[n] = true; count = count + 1 end
    end
  end
  return set, count
end

-- Load the worktree's current file. auto: only when it differs from what's shown (after answers).
refresh = function(auto)
  local cmd = { S.python, S.script, "snapshot", "--file=" .. S.file }
  if has_commit() then table.insert(cmd, "--commit=" .. S.commit) end
  vim.system(cmd, { text = true, cwd = S.repo }, function(res)
    vim.schedule(function()
      if res.code ~= 0 then
        if not auto then vim.notify(vim.trim(res.stderr), vim.log.levels.ERROR) end
        return
      end
      local data = vim.json.decode(res.stdout)
      if vim.deep_equal(data.content, S.content) then
        if not auto then vim.notify("The code pane already shows the latest version.") end
        return
      end
      -- keep the cursor on the same code
      local row = vim.api.nvim_win_get_cursor(ui.codewin)[1]
      local text = S.content[row]
      local recent, nchanged = recent_lines(S.content, data.content)
      if not has_commit() then recent = nil elseif ui.own_write then recent = {} end
      S.view = "latest"
      ui.errors = {}
      set_code(data.content, data.added, data.removed, data.history, recent)
      local best = math.min(row, math.max(1, #data.content))
      if text then
        local dist
        for i, l in ipairs(data.content) do
          if l == text and (not dist or math.abs(i - row) < dist) then best, dist = i, math.abs(i - row) end
        end
      end
      vim.api.nvim_win_set_cursor(ui.codewin, { best, 0 })
      ui.last_line = -1 -- the agent gets told the line again next time
      code_bar()
      ui.shown = nil
      on_line(best)
      if not ui.own_write then
        vim.notify("↻ " .. S.file .. " changed in the worktree (" .. nchanged .. " line"
          .. (nchanged == 1 and "" or "s") .. ", bright yellow). Showing the latest.")
      end
    end)
  end)
end

-- ---------------------------------------------------------------------------
-- Layout
-- ---------------------------------------------------------------------------

function M.open(path)
  local f = assert(io.open(path))
  S = vim.json.decode(f:read("*a"))
  f:close()
  os.remove(path)
  if S.agent == vim.NIL then S.agent = nil end
  if S.log == vim.NIL then S.log = nil end
  set_hl()
  ui.hist, ui.errors = {}, {}

  -- code pane (top)
  ui.code = scratch("review://" .. (has_commit() and S.commit:sub(1, 7) or "worktree") .. "/" .. S.file)
  local ft = vim.filetype.match({ filename = S.file, buf = ui.code })
  if ft then vim.bo[ui.code].filetype = ft end
  set_code(S.content, S.added, S.removed, S.history, false)
  ui.codewin = vim.api.nvim_get_current_win()
  vim.api.nvim_win_set_buf(ui.codewin, ui.code)
  code_bar()
  for opt, val in pairs({ number = true, cursorline = true, signcolumn = "yes:2", wrap = false }) do
    vim.wo[ui.codewin][opt] = val
  end

  -- thread pane (middle)
  ui.log = scratch("review://thread")
  vim.bo[ui.log].filetype = "markdown"
  vim.cmd("botright split")
  ui.logwin = vim.api.nvim_get_current_win()
  vim.api.nvim_win_set_buf(ui.logwin, ui.log)
  for opt, val in pairs({ number = false, relativenumber = false, signcolumn = "no", wrap = true,
    linebreak = true, breakindent = true, cursorline = false }) do
    vim.wo[ui.logwin][opt] = val
  end
  vim.bo[ui.log].modifiable = false

  -- input (bottom)
  ui.input = scratch("review://input")
  vim.bo[ui.input].buftype = "prompt"
  vim.fn.prompt_setprompt(ui.input, "you › ")
  vim.fn.prompt_setcallback(ui.input, function(text)
    vim.schedule(function() -- keep only the fresh prompt line
      local n = vim.api.nvim_buf_line_count(ui.input)
      if n > 1 then vim.api.nvim_buf_set_lines(ui.input, 0, n - 1, false, {}) end
    end)
    send(text)
  end)
  vim.cmd("botright split")
  ui.inwin = vim.api.nvim_get_current_win()
  vim.api.nvim_win_set_buf(ui.inwin, ui.input)
  for opt, val in pairs({ number = false, relativenumber = false, signcolumn = "no", wrap = true,
    winfixheight = true }) do
    vim.wo[ui.inwin][opt] = val
  end

  local total = vim.o.lines - 2
  vim.api.nvim_win_set_height(ui.inwin, 2)
  vim.api.nvim_win_set_height(ui.codewin, math.floor(total * 0.5))

  -- cursor and line tracking
  local start = math.min(math.max(1, S.start_line or 1), math.max(1, #S.content))
  ui.last_line = start
  vim.api.nvim_win_set_cursor(ui.codewin, { start, 0 })
  vim.api.nvim_win_call(ui.codewin, function() vim.cmd("normal! zz") end)
  vim.api.nvim_create_autocmd("CursorMoved", {
    buffer = ui.code,
    callback = function() on_line(vim.api.nvim_win_get_cursor(ui.codewin)[1]) end,
  })
  on_line(start)
  watch()

  -- keys
  local function map(buf, modes, lhs, fn)
    vim.keymap.set(modes, lhs, fn, { buffer = buf, nowait = true, silent = true })
  end
  map(ui.code, "n", "<Tab>", focus_input)
  map(ui.code, "n", "<CR>", focus_input)
  map(ui.code, "n", "c", comment)
  map(ui.code, "n", "q", quit)
  map(ui.code, "n", "]h", function() jump_change(1) end)
  map(ui.code, "n", "[h", function() jump_change(-1) end)
  map(ui.code, "n", "]t", function() jump_thread(1) end)
  map(ui.code, "n", "[t", function() jump_thread(-1) end)
  map(ui.code, "n", "L", open_log)
  map(ui.code, "n", "R", function() refresh(false) end)
  map(ui.log, "n", "<Tab>", focus_input)
  map(ui.log, "n", "i", focus_input)
  map(ui.log, "n", "q", quit)
  map(ui.log, "n", "L", open_log)
  map(ui.input, { "n", "i" }, "<Tab>", focus_code)
  map(ui.input, "n", "q", quit)

  -- these buffers aren't files; don't let :q leave stray windows
  vim.api.nvim_create_autocmd("QuitPre", {
    callback = function()
      if not ui.quitting then ui.quitting = true; vim.cmd("qa!") end
    end,
  })

  vim.api.nvim_set_current_win(ui.codewin)
end

return M
