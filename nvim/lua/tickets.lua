-- Ticket picker for docs/PLAN.md (Space ft). Data comes from ~/.config/tickets/tickets.py,
-- the same reader lazygit's `I` popup uses.
--
--   <CR>   open the ticket in PLAN.md (main worktree)
--   <C-w>  switch to the ticket's worktree
--   <C-d>  diff the ticket's branch against main (Diffview)
--   <C-g>  open lazygit in the ticket's worktree

local M = {}

local SCRIPT = vim.fn.expand("~/.config/tickets/tickets.py")

local state_hl = {
  done = "DiagnosticOk",
  review = "DiagnosticWarn",
  progress = "DiagnosticInfo",
  ready = "Normal",
  blocked = "Comment",
}

local function load()
  local out = vim.fn.system({ "python3", SCRIPT, "list", "--json" })
  if vim.v.shell_error ~= 0 then
    vim.notify("tickets: " .. out, vim.log.levels.ERROR)
    return nil
  end
  local ok, data = pcall(vim.json.decode, out)
  if not ok then
    vim.notify("tickets: couldn't read ticket list", vim.log.levels.ERROR)
    return nil
  end
  return data
end

local function need_worktree(t)
  if t.worktree == vim.NIL or not t.worktree then
    vim.notify(t.id .. " has no worktree yet", vim.log.levels.WARN)
    return false
  end
  return true
end

function M.pick(opts)
  opts = opts or {}
  local data = load()
  if not data then return end

  local pickers = require("telescope.pickers")
  local finders = require("telescope.finders")
  local previewers = require("telescope.previewers")
  local conf = require("telescope.config").values
  local actions = require("telescope.actions")
  local action_state = require("telescope.actions.state")
  local entry_display = require("telescope.pickers.entry_display")

  local displayer = entry_display.create({
    separator = " ",
    items = { { width = 1 }, { width = 4 }, { width = 38 }, { remaining = true } },
  })

  pickers.new(opts, {
    prompt_title = "Tickets (PLAN.md)",
    finder = finders.new_table({
      results = data.tickets,
      entry_maker = function(t)
        return {
          value = t,
          ordinal = table.concat({ t.id, t.title, t.state, t.branch ~= vim.NIL and t.branch or "" }, " "),
          display = function()
            return displayer({
              { t.icon, state_hl[t.state] },
              { t.id, "TelescopeResultsIdentifier" },
              t.title:gsub("`", ""),
              { t.summary, "Comment" },
            })
          end,
        }
      end,
    }),
    sorter = conf.generic_sorter(opts),
    previewer = previewers.new_buffer_previewer({
      title = "Ticket",
      define_preview = function(self, entry)
        local buf = self.state.bufnr
        vim.api.nvim_buf_set_lines(buf, 0, -1, false, vim.split(entry.value.md, "\n"))
        vim.bo[buf].filetype = "markdown"
        vim.api.nvim_win_set_option(self.state.winid, "wrap", true)
        vim.api.nvim_win_set_option(self.state.winid, "conceallevel", 2)
        pcall(function() require("render-markdown").enable() end)
      end,
    }),
    attach_mappings = function(bufnr, map)
      local function selected()
        return action_state.get_selected_entry().value
      end

      actions.select_default:replace(function()
        local t = selected()
        actions.close(bufnr)
        if data.plan and data.plan ~= vim.NIL then
          vim.cmd("edit " .. vim.fn.fnameescape(data.plan))
          vim.api.nvim_win_set_cursor(0, { t.line, 0 })
          vim.cmd("normal! zt")
        end
      end)

      map({ "i", "n" }, "<C-w>", function()
        local t = selected()
        if not need_worktree(t) then return end
        actions.close(bufnr)
        require("git-worktree").switch_worktree(t.worktree)
      end)

      map({ "i", "n" }, "<C-d>", function()
        local t = selected()
        if t.branch == vim.NIL or not t.branch then
          vim.notify(t.id .. " has no branch yet", vim.log.levels.WARN)
          return
        end
        actions.close(bufnr)
        vim.cmd("DiffviewOpen main..." .. t.branch)
      end)

      map({ "i", "n" }, "<C-g>", function()
        local t = selected()
        if not need_worktree(t) then return end
        actions.close(bufnr)
        local prev = vim.fn.getcwd()
        vim.cmd("cd " .. vim.fn.fnameescape(t.worktree))
        vim.cmd("LazyGit")
        vim.cmd("cd " .. vim.fn.fnameescape(prev))
      end)

      return true
    end,
  }):find()
end

-- Dependency graph (Space fT): the whole plan by step, or one ticket's lineage.
--   <CR>  open the ticket under the cursor in PLAN.md
--   l     lineage of the ticket under the cursor (what it needs / unblocks)
--   g     back to the whole graph
--   q     close
local ICON_HL = { ["✓"] = "DiagnosticOk", ["●"] = "DiagnosticWarn", ["◐"] = "DiagnosticInfo",
  ["○"] = "Normal", ["⊘"] = "Comment" }

function M.graph()
  local data = load()
  if not data then return end
  local by_id = {}
  for _, t in ipairs(data.tickets) do by_id[t.id] = t end

  vim.cmd("tabnew")
  local buf = vim.api.nvim_get_current_buf()
  vim.bo[buf].buftype, vim.bo[buf].bufhidden, vim.bo[buf].swapfile = "nofile", "wipe", false
  pcall(vim.api.nvim_buf_set_name, buf, "tickets://graph")
  vim.wo.number, vim.wo.relativenumber, vim.wo.wrap = false, false, false
  local ns = vim.api.nvim_create_namespace("tickets_graph")

  local function show(args, title)
    local cmd = { "python3", SCRIPT, "graph" }
    vim.list_extend(cmd, args)
    local out = vim.fn.system(cmd)
    vim.bo[buf].modifiable = true
    vim.api.nvim_buf_set_lines(buf, 0, -1, false, vim.split(out, "\n", { trimempty = true }))
    vim.bo[buf].modifiable = false
    vim.api.nvim_buf_clear_namespace(buf, ns, 0, -1)
    for i, line in ipairs(vim.api.nvim_buf_get_lines(buf, 0, -1, false)) do
      if line:match("^Step %d") or line:match("^Needs:") or line:match("^Unblocks:") then
        vim.api.nvim_buf_set_extmark(buf, ns, i - 1, 0, { end_row = i, hl_group = "Title" })
      end
      for _, icon in ipairs(vim.tbl_keys(ICON_HL)) do
        local s0 = line:find(icon, 1, true)
        if s0 then
          local id_s, id_e = line:find("T%d+", s0)
          vim.api.nvim_buf_set_extmark(buf, ns, i - 1, s0 - 1, { end_col = id_e or (s0 - 1 + #icon), hl_group = ICON_HL[icon] })
        end
      end
      local a = line:find("← ", 1, true) or line:find("(above)", 1, true)
      if a then vim.api.nvim_buf_set_extmark(buf, ns, i - 1, a - 1, { end_col = #line, hl_group = "Comment" }) end
    end
    vim.wo.winbar = " " .. title .. "%=%#Comment#Enter open · l lineage · g whole graph · q close "
  end

  local function ticket_under_cursor()
    local line = vim.api.nvim_get_current_line()
    local icon_at = nil
    for icon in pairs(ICON_HL) do icon_at = icon_at or line:find(icon, 1, true) end
    local id = line:match("T%d+", icon_at or 1)
    return id and by_id[id]
  end

  local opts = { buffer = buf, nowait = true, silent = true }
  vim.keymap.set("n", "q", "<cmd>tabclose<cr>", opts)
  vim.keymap.set("n", "g", function() show({}, "Dependency graph") end, opts)
  vim.keymap.set("n", "l", function()
    local t = ticket_under_cursor()
    if t then show({ t.id }, t.id .. " lineage") end
  end, opts)
  vim.keymap.set("n", "<CR>", function()
    local t = ticket_under_cursor()
    if not t or not data.plan or data.plan == vim.NIL then return end
    vim.cmd("tabclose")
    vim.cmd("edit " .. vim.fn.fnameescape(data.plan))
    vim.api.nvim_win_set_cursor(0, { t.line, 0 })
    vim.cmd("normal! zt")
  end, opts)
  show({}, "Dependency graph")
end

return M
