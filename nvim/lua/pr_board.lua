-- PR review board (Space fp): pick a review from ~/notes/pr-reviews/ (written by the pr-review skill),
-- then read it next to the changed files and talk it through with an expert agent.
-- Backend: ~/.config/prs/pr_review.py.
--
--  ┌ files ─────┬ analysis ─────────────────────────┬ verdict ───────────┐
--  │ in reading │ summary, goal, what changed,       ├ expert (Claude)    │
--  │ order      │ history, risks, questions          │                    │
--  │ (+ note)   │                                    │ you ›              │
--  └────────────┴────────────────────────────────────┴────────────────────┘
--
-- Everything a review produces stays in its folder: review.md (the analysis, which the expert can update)
-- and chat.md (the conversation). The PR is checked out in its own worktree, <clone>-reviews/pr-<n>,
-- detached at the PR's head: your own checkout is never touched.
--
--   Enter   open the file under the cursor (checks the PR out first if needed)
--   D       diff of the whole PR vs its base, at that file (Diffview)
--   g       check the PR out / update its worktree to the PR's latest commit
--   c       message the expert                     V   ask the expert to reassess the verdict
--   u       new commits on the PR? update the worktree and have the expert update the analysis
--   o       open the PR in the browser             e   edit review.md
--   L       lazygit in the review worktree         p   switch to another review
--   Tab     next pane                              r   reload           q   close

local M = {}
local SCRIPT = vim.fn.expand("~/.config/prs/pr_review.py")
local ns = vim.api.nvim_create_namespace("pr_board")
local SPIN = { "⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏" }
local LIST_W = 46
local P -- the open board
local inline_ns = vim.api.nvim_create_namespace("pr_board_inline")
local KIND = { bug = { "bug", "PRKBug" }, risk = { "risk", "PRKRisk" }, question = { "question", "PRKQuestion" },
  nit = { "nit", "PRKNit" }, good = { "good", "PRKGood" }, note = { "note", "PRKNote" } }

local VERDICT = {
  ["Approve"] = { "✓ Approve", "PRApprove" },
  ["Request changes"] = { "✗ Request changes", "PRChanges" },
  ["Comment"] = { "● Comment", "PRComment" },
}

local function set_hl()
  local hl = vim.api.nvim_set_hl
  hl(0, "PRTitle", { fg = "#7aa2f7", bold = true })
  hl(0, "PRDim", { fg = "#565f89", italic = true })
  hl(0, "PRDir", { fg = "#565f89" })
  hl(0, "PRAdd", { fg = "#9ece6a" })
  hl(0, "PRDel", { fg = "#f7768e" })
  hl(0, "PRYou", { fg = "#7aa2f7", bold = true })
  hl(0, "PRExpert", { fg = "#bb9af7", bold = true })
  hl(0, "PRWarn", { fg = "#ff9e64" })
  hl(0, "PRErr", { fg = "#f7768e" })
  hl(0, "PRNote", { fg = "#a9b1d6", italic = true })
  hl(0, "PRApprove", { fg = "#1a1b26", bg = "#9ece6a", bold = true })
  hl(0, "PRChanges", { fg = "#1a1b26", bg = "#f7768e", bold = true })
  hl(0, "PRComment", { fg = "#1a1b26", bg = "#e0af68", bold = true })
  hl(0, "PRKBug", { fg = "#f7768e", bold = true })
  hl(0, "PRKRisk", { fg = "#ff9e64", bold = true })
  hl(0, "PRKQuestion", { fg = "#e0af68", bold = true })
  hl(0, "PRKNit", { fg = "#787c99", bold = true })
  hl(0, "PRKGood", { fg = "#9ece6a", bold = true })
  hl(0, "PRKNote", { fg = "#7aa2f7", bold = true })
  hl(0, "PRInline", { fg = "#c0caf5", bg = "#1f2335", italic = true })
  hl(0, "PRInlineBar", { fg = "#bb9af7", bg = "#1f2335" })
end

-- ---------------------------------------------------------------------------
-- Helpers
-- ---------------------------------------------------------------------------

local function esc(s) return (tostring(s):gsub("%%", "%%%%")) end
local function valid(win) return win and vim.api.nvim_win_is_valid(win) end
local function alive(p) return p and p == P and not p.closed and vim.api.nvim_tabpage_is_valid(p.tab) end
local function nonil(v) if v == vim.NIL then return nil end return v end
local function python() return vim.fn.exepath("python3") ~= "" and vim.fn.exepath("python3") or "python3" end
local function err_of(res) return vim.trim((res.stderr ~= "" and res.stderr) or res.stdout or "failed") end

local function ago(ts)
  if not ts then return "" end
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

local function win_opts(win, o)
  local wo = vim.wo[win]
  wo.number, wo.relativenumber, wo.signcolumn, wo.foldcolumn = false, false, "no", "0"
  wo.cursorline, wo.wrap, wo.linebreak, wo.spell, wo.list = o.cursorline or false, o.wrap or false, true, false, false
  wo.conceallevel = 2
  wo.winfixwidth, wo.winfixheight = o.fixw or false, o.fixh or false
end

-- Run the backend: args after the script; stdin optional; cb(res) on the main loop.
local function backend(args, stdin, cb)
  local cmd = { python(), SCRIPT }
  vim.list_extend(cmd, args)
  return vim.system(cmd, { text = true, stdin = stdin }, function(res) vim.schedule(function() cb(res) end) end)
end

local function wrap(text, width)
  local out = {}
  for _, para in ipairs(vim.split(text or "", "\n", { plain = true })) do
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

-- ---------------------------------------------------------------------------
-- Inline comments: the expert's `## Comments`, under their lines in Diffview and in opened files
-- ---------------------------------------------------------------------------

local function comments_for(path)
  local out = {}
  for _, c in ipairs((P and P.data and P.data.comments) or {}) do
    if c.path == path then table.insert(out, c) end
  end
  return out
end

-- The changed file a buffer shows on the PR's side: a file in the review worktree, or Diffview's copy at its HEAD.
local function head_path(buf)
  if not (P and alive(P)) then return nil end
  local wt = nonil(P.data.worktree)
  if not wt then return nil end
  local name = vim.api.nvim_buf_get_name(buf)
  local root = vim.fn.resolve(wt.path) .. "/"
  local resolved = vim.fn.resolve(name)
  if resolved:sub(1, #root) == root then return resolved:sub(#root + 1) end
  if name:sub(1, #wt.path + 1) == wt.path .. "/" then return name:sub(#wt.path + 2) end
  local sha = wt.sha:sub(1, 11)
  return name:match("^diffview://.-/" .. sha .. "/(.+)$")
end

local function comment_lines(c, width)
  local k = KIND[c.kind] or KIND.note
  local where = c["end"] ~= c.line and string.format(" (lines %d-%d)", c.line, c["end"]) or ""
  local body = wrap(c.text .. where, math.max(30, width - #k[1] - 8))
  local out = {}
  for i, l in ipairs(body) do
    local label = i == 1 and (" " .. k[1] .. " ") or string.rep(" ", #k[1] + 2)
    table.insert(out, { { "  ▎", "PRInlineBar" }, { label, k[2] }, { l .. " ", "PRInline" } })
  end
  return out
end

-- Map a line of the PR's side to the base side, through the diff of the two buffers.
local function base_line(head_buf, base_buf, line)
  local a = table.concat(vim.api.nvim_buf_get_lines(base_buf, 0, -1, false), "\n") .. "\n"
  local b = table.concat(vim.api.nvim_buf_get_lines(head_buf, 0, -1, false), "\n") .. "\n"
  local ok, hunks = pcall(vim.diff, a, b, { result_type = "indices" })
  if not ok then return line end
  local offset = 0
  for _, h in ipairs(hunks) do
    local sa, ca, sb, cb = h[1], h[2], h[3], h[4]
    if line < sb then break end
    if line < sb + cb then return ca == 0 and sa or (sa + math.min(line - sb, ca - 1)) end
    offset = (sa + ca) - (sb + cb)
  end
  return line + offset
end

-- Draw the comments in every window of the current tab that shows a changed file on the PR's side; in a diff,
-- pad the other side with as many blank lines so the two stay aligned.
local function decorate_tab()
  if not (P and alive(P)) or #(P.data.comments or {}) == 0 then return end
  local wins = vim.api.nvim_tabpage_list_wins(0)
  for _, w in ipairs(wins) do
    local buf = vim.api.nvim_win_get_buf(w)
    local path = head_path(buf)
    local list = path and comments_for(path) or {}
    if #list > 0 then
      vim.api.nvim_buf_clear_namespace(buf, inline_ns, 0, -1)
      local other
      if vim.wo[w].diff then
        for _, w2 in ipairs(wins) do
          if w2 ~= w and vim.wo[w2].diff then other = vim.api.nvim_win_get_buf(w2) end
        end
        if other then vim.api.nvim_buf_clear_namespace(other, inline_ns, 0, -1) end
      end
      local n = vim.api.nvim_buf_line_count(buf)
      for _, c in ipairs(list) do
        local row = math.min(math.max(c["end"], 1), n) - 1
        local lines = comment_lines(c, vim.api.nvim_win_get_width(w))
        pcall(vim.api.nvim_buf_set_extmark, buf, inline_ns, row, 0, { virt_lines = lines })
        pcall(vim.api.nvim_buf_set_extmark, buf, inline_ns, math.min(c.line, n) - 1, 0,
          { sign_text = "◆", sign_hl_group = (KIND[c.kind] or KIND.note)[2] })
        if other then
          local fill = {}
          for i = 1, #lines do fill[i] = { { "", "" } } end
          local brow = math.min(base_line(buf, other, row + 1), vim.api.nvim_buf_line_count(other)) - 1
          pcall(vim.api.nvim_buf_set_extmark, other, inline_ns, math.max(brow, 0), 0, { virt_lines = fill })
        end
      end
    end
  end
end

local function inline_autocmds()
  local grp = vim.api.nvim_create_augroup("pr_board_inline", { clear = true })
  vim.api.nvim_create_autocmd("User", { group = grp, pattern = { "DiffviewDiffBufWinEnter", "DiffviewDiffBufRead" },
    callback = function() vim.schedule(decorate_tab) end })
  vim.api.nvim_create_autocmd("BufWinEnter", { group = grp, callback = function(ev)
    if head_path(ev.buf) then vim.schedule(decorate_tab) end
  end })
end

-- ---------------------------------------------------------------------------
-- Panes
-- ---------------------------------------------------------------------------

local function cur_file()
  if not valid(P.wins.files) then return nil end
  return P.data.files[vim.api.nvim_win_get_cursor(P.wins.files)[1]]
end

local function render_files()
  local d, lines = P.data, {}
  local adds, dels = 0, 0
  for i, f in ipairs(d.files) do
    adds, dels = adds + f.add, dels + f.del
    local stat = string.format("+%d −%d", f.add, f.del)
    local room = LIST_W - vim.fn.strdisplaywidth(stat) - 3
    local path = f.path
    if vim.fn.strdisplaywidth(path) > room then path = "…" .. vim.fn.strcharpart(path, vim.fn.strchars(path) - room + 1) end
    lines[i] = " " .. path
  end
  put(P.bufs.files, lines)
  for i, f in ipairs(d.files) do
    local line = lines[i]
    local slash = line:match("^.*()/")
    if slash then mark(P.bufs.files, i - 1, 1, slash, "PRDir") end
    local nc = #comments_for(f.path)
    pcall(vim.api.nvim_buf_set_extmark, P.bufs.files, ns, i - 1, 0, { virt_text_pos = "right_align", virt_text = {
      { nc > 0 and ("◆" .. nc .. "  ") or "", "PRExpert" },
      { "+" .. f.add, "PRAdd" }, { " " }, { "−" .. f.del, "PRDel" }, { " " } } })
  end
  -- under the list: the note on the file under the cursor, then the keys
  local f = cur_file() or d.files[1]
  local foot = { { { "" } } }
  if f and f.note ~= "" then
    for _, l in ipairs(wrap(f.note, LIST_W - 3)) do table.insert(foot, { { " " .. l, "PRNote" } }) end
    table.insert(foot, { { "" } })
  end
  for _, c in ipairs(f and comments_for(f.path) or {}) do
    local k = KIND[c.kind] or KIND.note
    local body = wrap(c.text, LIST_W - 4 - #k[1] - #tostring(c.line))
    for j, l in ipairs(body) do
      table.insert(foot, j == 1 and { { " " .. c.line .. " ", "PRDim" }, { k[1] .. " ", k[2] }, { l, "PRNote" } }
        or { { string.rep(" ", #tostring(c.line) + #k[1] + 3) .. l, "PRNote" } })
    end
  end
  if f and #comments_for(f.path) > 0 then table.insert(foot, { { "" } }) end
  table.insert(foot, { { " Enter open · D diff · g check out", "PRDim" } })
  if #lines > 0 then
    pcall(vim.api.nvim_buf_set_extmark, P.bufs.files, ns, #lines - 1, 0, { virt_lines = foot })
  end
  vim.wo[P.wins.files].winbar = " %#PRTitle#Files%* · " .. #d.files .. "%=%#PRAdd#+" .. adds .. " %#PRDel#−" .. dels .. " "
end

local function render_analysis()
  local d, m = P.data, P.data.meta
  local lines = { "# " .. d.title, "" }
  local by = nonil(m.author) and (" by " .. m.author) or ""
  table.insert(lines, string.format("> %s#%s%s · %s ← %s · %s", m.repo and (m.repo .. " ") or "", m.number or "?", by,
    m.base or "?", m.head or "?", m.state or "?"))
  for _, name in ipairs({ "Summary", "Goal", "What changed", "History", "Risks", "Questions" }) do
    local text = nonil(d.sections[name])
    if text and vim.trim(text) ~= "" then
      vim.list_extend(lines, { "", "## " .. name, "" })
      vim.list_extend(lines, vim.split(text, "\n", { plain = true }))
    end
  end
  put(P.bufs.analysis, lines)
  local wt, right = nonil(d.worktree), "g check out"
  if wt then
    right = wt.current and ("checked out · " .. vim.fn.fnamemodify(wt.path, ":~")) or "worktree behind the analysis · g update"
  end
  if P.status and P.status.updated then right = "%#PRWarn#new commits since the analysis · u update%*" end
  if P.jobs.g then right = SPIN[P.frame] .. " checking out" end
  vim.wo[P.wins.analysis].winbar = " %#PRTitle#✦ Analysis%*%=%#PRDim#" .. right .. " "
end

local function render_verdict()
  local v = P.data.verdict
  local lines, kind = {}, nonil(v.kind)
  local head = kind and VERDICT[kind] or { "? no verdict", "PRDim" }
  lines[1] = " " .. head[1] .. " "
  local rest = vim.split(v.text or "", "\n", { plain = true })
  local body = {}
  for _, l in ipairs(rest) do
    if not l:match("^%*%*") or #body > 0 then table.insert(body, l) end
  end
  if nonil(v.reason) and v.reason ~= "" then vim.list_extend(lines, { "", v.reason }) end
  vim.list_extend(lines, { "" })
  vim.list_extend(lines, body)
  put(P.bufs.verdict, lines)
  mark(P.bufs.verdict, 0, 0, #lines[1], head[2])
  vim.wo[P.wins.verdict].winbar = " %#PRTitle#⚖ Verdict%*%=%#PRDim#V reassess "
end

local function render_chat()
  local lines, hls = {}, {}
  local function add(s, group, len) table.insert(lines, s); if group then table.insert(hls, { #lines - 1, group, len }) end end
  local entries = vim.deepcopy(P.data.chat or {})
  if #entries == 0 and not P.jobs.ask then
    add("Ask the expert anything about this PR: why a change was made, what it could break, the history of a "
      .. "file, what a test would show. It has read the analysis and can read the code and the PR.", "PRDim")
    add("")
  end
  for _, e in ipairs(entries) do
    local label = e.who == "you" and "you ›" or "expert ›"
    local group = e.who == "you" and "PRYou" or "PRExpert"
    local body = vim.split(e.text or "", "\n", { plain = true })
    if e.who == "you" then
      add(label .. " " .. body[1], group, #label)
      for i = 2, #body do add(body[i]) end
    else
      add(label, group, #label)
      for _, x in ipairs(body) do add(x) end
    end
    add("")
  end
  P.spin_row = nil
  if P.jobs.ask then
    local body = vim.split(P.jobs.ask.text, "\n", { plain = true })
    add("you › " .. body[1], "PRYou", 5)
    for i = 2, #body do add(body[i]) end
    add("")
    P.spin_row = #lines
    add(SPIN[P.frame] .. " the expert is looking into it… " .. elapsed(P.jobs.ask.started), "PRExpert")
  end
  put(P.bufs.chat, lines)
  for _, h in ipairs(hls) do
    if h[3] then mark(P.bufs.chat, h[1], 0, h[3], h[2])
    else pcall(vim.api.nvim_buf_set_extmark, P.bufs.chat, ns, h[1], 0, { end_row = h[1] + 1, hl_group = h[2] }) end
  end
  if valid(P.wins.chat) and vim.api.nvim_get_current_win() ~= P.wins.chat then
    pcall(vim.api.nvim_win_set_cursor, P.wins.chat, { math.max(1, #lines), 0 })
    pcall(vim.api.nvim_win_call, P.wins.chat, function() vim.cmd("normal! zb") end)
  end
  local state = P.jobs.ask and (SPIN[P.frame] .. " thinking") or "c message"
  vim.wo[P.wins.chat].winbar = " %#PRExpert#◆ Expert%* · claude%=%#PRDim#" .. state .. " "
end

local function render()
  if not alive(P) then return end
  render_files()
  render_analysis()
  render_verdict()
  render_chat()
end

-- ---------------------------------------------------------------------------
-- Data and actions
-- ---------------------------------------------------------------------------

local function load(dir)
  local res = vim.system({ python(), SCRIPT, "data", dir }, { text = true }):wait()
  local ok, data = pcall(vim.json.decode, res.stdout or "")
  if res.code ~= 0 or not ok then
    vim.notify("PR review: " .. err_of(res), vim.log.levels.ERROR)
    return nil
  end
  return data
end

local function review_mtime() return vim.fn.getftime(P.dir .. "/review.md") end

local function reload(quiet)
  local p = P
  backend({ "data", p.dir }, nil, function(res)
    if not alive(p) then return end
    local ok, data = pcall(vim.json.decode, res.stdout or "")
    if res.code ~= 0 or not ok then
      if not quiet then vim.notify("PR review: " .. err_of(res), vim.log.levels.ERROR) end
      return
    end
    p.data, p.mtime = data, review_mtime()
    render()
  end)
end

local function check_status(cb)
  local p = P
  backend({ "status", p.dir }, nil, function(res)
    if not alive(p) then return end
    local ok, st = pcall(vim.json.decode, res.stdout or "")
    if res.code == 0 and ok then
      p.status = st
      render_analysis()
    end
    if cb then cb(res.code == 0 and ok and st or nil, res) end
  end)
end

-- Check the PR out in its review worktree, then cb(worktree path).
local function checkout(cb)
  local p = P
  if p.jobs.g then return vim.notify("Already checking out…") end
  p.jobs.g = { started = os.time() }
  render_analysis()
  backend({ "checkout", p.dir }, nil, function(res)
    if not alive(p) then return end
    p.jobs.g = nil
    local ok, out = pcall(vim.json.decode, res.stdout or "")
    if res.code ~= 0 or not ok then
      render_analysis()
      return vim.notify("PR review: " .. err_of(res), vim.log.levels.ERROR)
    end
    backend({ "data", p.dir }, nil, function(r2)
      if not alive(p) then return end
      local ok2, data = pcall(vim.json.decode, r2.stdout or "")
      if ok2 and r2.code == 0 then p.data = data end
      render()
      if cb then cb(out.worktree) else
        vim.notify("PR checked out at " .. vim.fn.fnamemodify(out.worktree, ":~") .. " (" .. out.sha:sub(1, 7) .. ")")
      end
    end)
  end)
end

-- The worktree at the PR's head, checking it out first when it's missing or behind.
local function with_worktree(cb)
  local wt = nonil(P.data.worktree)
  if wt and wt.current then return cb(wt.path) end
  checkout(cb)
end

local function ask(text, shown)
  local p = P
  if p.jobs.ask then return vim.notify("The expert is still answering; wait for it.") end
  p.jobs.ask = { started = os.time(), text = shown or text }
  render_chat()
  backend({ "ask", p.dir }, text, function(res)
    if not alive(p) then return end
    p.jobs.ask = nil
    local ok, out = pcall(vim.json.decode, res.stdout or "")
    if res.code ~= 0 or not ok then
      vim.notify("Expert: " .. err_of(res), vim.log.levels.ERROR)
    elseif out.review_updated then
      vim.notify("The expert updated review.md.")
    end
    reload()
  end)
end

local function open_file()
  local f = cur_file()
  if not f then return end
  if f.note:lower():find("deleted") then return vim.notify(f.path .. " is deleted by this PR: D shows the diff.") end
  with_worktree(function(wt)
    vim.cmd("tabnew " .. vim.fn.fnameescape(wt .. "/" .. f.path))
    vim.bo.readonly = true
    local first = comments_for(f.path)[1]
    if first then pcall(vim.api.nvim_win_set_cursor, 0, { first.line, 0 }); vim.cmd("normal! zz") end
    vim.keymap.set("n", "q", "<cmd>tabclose<CR>", { buffer = 0, nowait = true, silent = true, desc = "Back to the PR board" })
  end)
end

local function diff()
  local f = cur_file()
  with_worktree(function(wt)
    local base = nonil(P.data.base_ref) or "origin/main"
    local cmd = "DiffviewOpen -C" .. vim.fn.fnameescape(wt) .. " " .. base .. "...HEAD"
    if f then cmd = cmd .. " --selected-file=" .. vim.fn.fnameescape(wt .. "/" .. f.path) end
    local ok, err = pcall(vim.cmd, cmd)
    if not ok then vim.notify("Diffview: " .. tostring(err), vim.log.levels.ERROR) end
  end)
end

local function update()
  vim.notify("Checking the PR for new commits…")
  check_status(function(st, res)
    if not st then return vim.notify("PR review: " .. err_of(res), vim.log.levels.ERROR) end
    if not st.updated then return vim.notify("No new commits since the analysis (" .. st.analysed:sub(1, 7) .. ").") end
    checkout(function()
      ask(string.format("The PR has new commits: it was at %s when analysed and is now at %s. Look at what changed "
        .. "since then (git diff %s %s), update review.md (every section that's affected, head_sha, reviewed), and tell "
        .. "me in a few lines what changed and whether the verdict moved.", st.analysed, st.head, st.analysed, st.head),
        "The PR has new commits: update the analysis.")
    end)
  end)
end

local function reassess()
  ask("Reassess the verdict. Re-read the diff and our conversation; if it should change, update the Verdict "
    .. "section of review.md. Then tell me the verdict and the reasons in a few lines.", "Reassess the verdict.")
end

-- ---------------------------------------------------------------------------
-- Board
-- ---------------------------------------------------------------------------

local function close()
  if P then P.closed = true end
  if P and P.timer then pcall(function() P.timer:stop(); P.timer:close() end) end
  if P and vim.api.nvim_tabpage_is_valid(P.tab) then
    if #vim.api.nvim_list_tabpages() > 1 then vim.cmd("tabclose") else vim.cmd("enew") end
  end
  P = nil
end

local ORDER = { "files", "analysis", "verdict", "chat", "input" }

local function cycle(dir)
  local w, names = vim.api.nvim_get_current_win(), {}
  for _, name in ipairs(ORDER) do if valid(P.wins[name]) then table.insert(names, name) end end
  local i = 1
  for k, name in ipairs(names) do if P.wins[name] == w then i = k end end
  local name = names[(i - 1 + dir) % #names + 1]
  vim.cmd("stopinsert")
  vim.api.nvim_set_current_win(P.wins[name])
  if name == "input" then vim.cmd("startinsert!") end
end

local function keys()
  local function map(names, lhs, fn, mode)
    for _, name in ipairs(names) do
      vim.keymap.set(mode or "n", lhs, fn, { buffer = P.bufs[name], nowait = true, silent = true })
    end
  end
  local panes = { "files", "analysis", "verdict", "chat" }
  map(panes, "q", close)
  map(panes, "<Tab>", function() cycle(1) end)
  map(panes, "<S-Tab>", function() cycle(-1) end)
  map(panes, "c", function() vim.api.nvim_set_current_win(P.wins.input); vim.cmd("startinsert!") end)
  map(panes, "g", function() checkout() end)
  map(panes, "D", diff)
  map(panes, "u", update)
  map(panes, "V", reassess)
  map(panes, "r", function() reload(); check_status() end)
  map(panes, "o", function() vim.ui.open(P.data.meta.url) end)
  map(panes, "e", function()
    local path = P.dir .. "/review.md"
    vim.cmd("tabnew " .. vim.fn.fnameescape(path))
  end)
  map(panes, "p", function() close(); M.open() end)
  map(panes, "L", function()
    with_worktree(function(wt)
      local prev = vim.fn.getcwd()
      vim.cmd("cd " .. vim.fn.fnameescape(wt))
      vim.cmd("LazyGit")
      vim.cmd("cd " .. vim.fn.fnameescape(prev))
    end)
  end)
  map({ "files" }, "<CR>", open_file)
  map({ "input" }, "<Tab>", function() cycle(1) end, { "n", "i" })
  map({ "input" }, "<S-Tab>", function() cycle(-1) end, { "n", "i" })
  map({ "input" }, "<Esc>", function()
    vim.cmd("stopinsert")
    vim.api.nvim_set_current_win(P.wins.files)
  end, { "n", "i" })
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

local function open_review(dir)
  local data = load(dir)
  if not data then return end
  vim.cmd("tabnew")
  P = { tab = vim.api.nvim_get_current_tabpage(), dir = dir, data = data, bufs = {}, wins = {}, jobs = {}, frame = 1 }
  P.mtime = review_mtime()
  local p, bufs, wins = P, P.bufs, P.wins
  bufs.files = scratch("pr://files")
  bufs.analysis = scratch("pr://analysis", "markdown")
  bufs.verdict = scratch("pr://verdict", "markdown")
  bufs.chat = scratch("pr://expert", "markdown")
  bufs.input = prompt_buf("pr://expert-input", "you › ", function(text) ask(text) end)

  local empty = vim.api.nvim_get_current_buf()
  wins.files = vim.api.nvim_get_current_win()
  vim.api.nvim_win_set_buf(wins.files, bufs.files)
  pcall(vim.api.nvim_buf_delete, empty, { force = true })
  vim.cmd("rightbelow vsplit")
  wins.analysis = vim.api.nvim_get_current_win()
  vim.api.nvim_win_set_buf(wins.analysis, bufs.analysis)
  vim.cmd("rightbelow vsplit")
  wins.verdict = vim.api.nvim_get_current_win()
  vim.api.nvim_win_set_buf(wins.verdict, bufs.verdict)
  vim.cmd("rightbelow split")
  wins.chat = vim.api.nvim_get_current_win()
  vim.api.nvim_win_set_buf(wins.chat, bufs.chat)
  vim.cmd("rightbelow split")
  wins.input = vim.api.nvim_get_current_win()
  vim.api.nvim_win_set_buf(wins.input, bufs.input)

  local right_w = math.max(52, math.floor(vim.o.columns * 0.32))
  local total = vim.o.lines - vim.o.cmdheight - 2
  vim.api.nvim_win_set_width(wins.files, LIST_W)
  vim.api.nvim_win_set_width(wins.verdict, right_w)
  vim.api.nvim_win_set_height(wins.input, 3)
  vim.api.nvim_win_set_height(wins.verdict, math.max(8, math.floor(total * 0.28)))
  win_opts(wins.files, { cursorline = true, fixw = true })
  win_opts(wins.analysis, { wrap = true })
  win_opts(wins.verdict, { wrap = true, fixh = true })
  win_opts(wins.chat, { wrap = true })
  win_opts(wins.input, { wrap = true, fixh = true })
  vim.wo[wins.input].winbar = "%#PRDim# Enter send to the expert · Esc back to the files "

  keys()
  render()
  vim.api.nvim_set_current_win(wins.files)
  check_status()

  vim.api.nvim_create_autocmd("CursorMoved", { buffer = bufs.files, callback = function()
    if alive(p) then render_files() end
  end })
  local saved = vim.o.laststatus
  vim.o.laststatus = 3
  local grp = vim.api.nvim_create_augroup("pr_board", { clear = true })
  vim.api.nvim_create_autocmd("TabLeave", { group = grp, callback = function()
    if alive(p) and vim.api.nvim_get_current_tabpage() == p.tab then vim.o.laststatus = saved end
  end })
  vim.api.nvim_create_autocmd("TabEnter", { group = grp, callback = function()
    if alive(p) and vim.api.nvim_get_current_tabpage() == p.tab then
      vim.o.laststatus = 3
      if review_mtime() ~= p.mtime then reload(true) end -- e.g. edited with e
    end
  end })
  vim.api.nvim_create_autocmd("TabClosed", { group = grp, callback = function()
    if not vim.api.nvim_tabpage_is_valid(p.tab) then
      vim.o.laststatus = saved
      p.closed = true
      if p.timer then pcall(function() p.timer:stop(); p.timer:close() end) end
      if P == p then P = nil end
    end
  end })
  local ticks = 0
  P.timer = vim.uv.new_timer()
  P.timer:start(120, 120, vim.schedule_wrap(function()
    if not alive(p) then return end
    ticks = ticks + 1
    if next(p.jobs) then
      p.frame = p.frame % #SPIN + 1
      if p.jobs.ask and p.spin_row and vim.api.nvim_buf_is_valid(p.bufs.chat) then
        vim.bo[p.bufs.chat].modifiable = true
        pcall(vim.api.nvim_buf_set_lines, p.bufs.chat, p.spin_row, p.spin_row + 1, false,
          { SPIN[p.frame] .. " the expert is looking into it… " .. elapsed(p.jobs.ask.started) })
        vim.bo[p.bufs.chat].modifiable = false
      end
      if ticks % 4 == 0 then
        vim.wo[p.wins.chat].winbar = " %#PRExpert#◆ Expert%* · claude%=%#PRDim#"
          .. (p.jobs.ask and (SPIN[p.frame] .. " thinking") or "c message") .. " "
        if p.jobs.g then render_analysis() end
      end
    end
    if ticks % 40 == 0 and not p.jobs.ask and review_mtime() ~= p.mtime then
      reload(true) -- the skill re-ran, or review.md was edited
    end
  end))
end

-- Pick a review from the reviews folder, then open the board on it.
function M.open()
  set_hl()
  inline_autocmds()
  if P and alive(P) then
    vim.api.nvim_set_current_tabpage(P.tab)
    return
  end
  local res = vim.system({ python(), SCRIPT, "list" }, { text = true }):wait()
  local ok, found = pcall(vim.json.decode, res.stdout or "")
  if res.code ~= 0 or not ok then
    vim.notify("PR review: " .. err_of(res), vim.log.levels.ERROR)
    return
  end
  local dir = vim.fn.fnamemodify(found.dir, ":~")
  if #found.reviews == 0 then
    vim.notify("No PR reviews found in " .. dir .. ".\nAsk Claude Code or Codex to review a PR "
      .. "(\"review <PR url>\": the pr-review skill).", vim.log.levels.WARN)
    return
  end
  local function label(r)
    local v = nonil(r.verdict) and VERDICT[r.verdict] and VERDICT[r.verdict][1] or "no verdict"
    return string.format("%s  ·  %s#%s  ·  %s  ·  %s", r.title, nonil(r.repo) and (r.repo .. " ") or "", r.number or "?", v,
      ago(r.mtime))
  end
  if not pcall(require, "telescope") then
    vim.ui.select(found.reviews, { prompt = "PR review (" .. dir .. ")", format_item = label }, function(r)
      if r then open_review(r.dir) end
    end)
    return
  end
  local pickers, finders = require("telescope.pickers"), require("telescope.finders")
  local conf, actions = require("telescope.config").values, require("telescope.actions")
  local action_state = require("telescope.actions.state")
  pickers.new({}, {
    prompt_title = "PR reviews (" .. dir .. ")",
    finder = finders.new_table({
      results = found.reviews,
      entry_maker = function(r)
        return { value = r, display = label(r), ordinal = r.title .. " " .. (nonil(r.repo) or "") .. " " .. (r.number or ""),
                 path = r.path }
      end,
    }),
    sorter = conf.generic_sorter({}),
    previewer = conf.file_previewer({}),
    attach_mappings = function(bufnr)
      actions.select_default:replace(function()
        local entry = action_state.get_selected_entry()
        actions.close(bufnr)
        if entry then vim.schedule(function() open_review(entry.value.dir) end) end
      end)
      return true
    end,
  }):find()
end

return M
