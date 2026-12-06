-- Notebooks in Neovim: open a .ipynb as a Python file with `# %%` cells (jupytext), run cells in a Jupyter
-- kernel with the output under each cell (molten), and draw plots inline when the terminal can (image.nvim).
--
-- The Python side lives in ~/.local/share/nvim-jupyter-venv (install.sh creates it): pynvim, jupyter_client,
-- jupytext, pandas, matplotlib, plotly, clickhouse-connect, and the "python3-nvim" kernel. Projects can register
-- their own kernel: `.venv/bin/python -m ipykernel install --user --name <project>`, then Space ri picks it.
--
-- Inline images need the terminal's graphics protocol. Ghostty has it; herdr may not pass it through, so inside
-- herdr images are off unless NVIM_IMAGES=1 (Space rI tells you how to check). Without them, plots open in the
-- browser or image viewer (Space rp).
--
--   Space ri  start the notebook's kernel        Space rk  pick another kernel          Space rr  run the cell        Space ra  run all cells
--   Space rl  run the line   (visual) Space rr  run the selection        Space rn  run the cell and go to the next
--   Space ro  open the cell's output             Space rh  hide output         Space rd  delete the cell's output
--   Space rp  open the plot in a viewer          Space rx  interrupt           Space rR  restart the kernel
--   Space rc  new cell below                     ]] / [[   next / previous cell
--   Space rN  new notebook                       Space rI  check whether inline images work here

local VENV = vim.fn.expand("~/.local/share/nvim-jupyter-venv")
local inside_herdr = vim.env.TERM_PROGRAM == "herdr" or vim.env.HERDR_ENV == "1"
local IMAGES = vim.env.NVIM_IMAGES == "1" or (vim.env.NVIM_IMAGES ~= "0" and not inside_herdr)

if vim.fn.executable(VENV .. "/bin/python") == 1 then
  vim.g.python3_host_prog = VENV .. "/bin/python" -- molten is a Python remote plugin: it needs pynvim there
end

-- Cell boundaries: lines starting with `# %%` (jupytext's percent format).
local CELL = "^# %%"

local function cell_range(row)
  local last = vim.api.nvim_buf_line_count(0)
  local start, stop = 1, last
  for r = row, 1, -1 do
    if vim.fn.getline(r):match(CELL) then start = r + 1; break end
  end
  for r = row + 1, last do
    if vim.fn.getline(r):match(CELL) then stop = r - 1; break end
  end
  while stop > start and vim.trim(vim.fn.getline(stop)) == "" do stop = stop - 1 end
  return start, stop
end

local function run_range(a, b)
  if b < a then return end
  local ok, err = pcall(vim.fn.MoltenEvaluateRange, a, b)
  if not ok then vim.notify("Start a kernel first: Space ri (" .. tostring(err) .. ")", vim.log.levels.WARN) end
end

local function run_cell()
  local a, b = cell_range(vim.fn.line("."))
  run_range(a, b)
end

local function next_cell(dir)
  local row, last = vim.fn.line("."), vim.api.nvim_buf_line_count(0)
  local r = row + dir
  while r >= 1 and r <= last do
    if vim.fn.getline(r):match(CELL) then
      vim.api.nvim_win_set_cursor(0, { math.min(r + 1, last), 0 })
      return true
    end
    r = r + dir
  end
  return false
end

local function run_all()
  local last, cells = vim.api.nvim_buf_line_count(0), {}
  local r = 1
  while r <= last do
    local a, b = cell_range(r)
    if b >= a and not vim.fn.getline(a):match(CELL) then table.insert(cells, { a, b }) end
    r = b + 2
    while r <= last and not vim.fn.getline(r - 1):match(CELL) do r = r + 1 end
  end
  for _, c in ipairs(cells) do run_range(c[1], c[2]) end
end

local function new_notebook()
  vim.ui.input({ prompt = "New notebook (path, .ipynb): ", default = vim.fn.getcwd() .. "/analysis.ipynb",
    completion = "file" }, function(path)
    if not path or path == "" then return end
    path = vim.fn.fnamemodify(vim.fn.expand(path), ":p")
    if not path:match("%.ipynb$") then path = path .. ".ipynb" end
    if vim.fn.filereadable(path) == 0 then
      local nb = { cells = { { cell_type = "code", execution_count = vim.NIL, metadata = vim.empty_dict(), outputs = {},
        source = { "import pandas as pd\n" } } }, metadata = { kernelspec = { name = "python3-nvim",
        display_name = "Python 3 (nvim)", language = "python" }, language_info = { name = "python" } },
        nbformat = 4, nbformat_minor = 5 }
      vim.fn.mkdir(vim.fn.fnamemodify(path, ":h"), "p")
      vim.fn.writefile({ vim.json.encode(nb) }, path)
    end
    vim.cmd("edit " .. vim.fn.fnameescape(path))
  end)
end

-- Start the notebook's own kernel (its metadata names it), or ask which one.
local function init_kernel()
  for _, line in ipairs(vim.api.nvim_buf_get_lines(0, 0, 30, false)) do
    local name = line:match("^#%s+name:%s*(%S+)")
    if name then
      local ok = pcall(vim.cmd, "MoltenInit " .. name)
      if ok then return end
    end
  end
  vim.cmd("MoltenInit")
end

local function check_images()
  local lines = {
    "Inline images " .. (IMAGES and "are ON here." or "are OFF here" .. (inside_herdr and " (inside herdr)." or ".")),
    "",
    "To check whether this terminal shows them: quit Neovim and run",
    "  NVIM_IMAGES=1 nvim /tmp/plot-test.ipynb",
    "then Space ri, and run a cell with:",
    "  import matplotlib.pyplot as plt; plt.plot([1, 3, 2]); plt.show()",
    "A plot under the cell means it works: add `export NVIM_IMAGES=1` to ~/.zshrc.",
    "Garbage or nothing means it doesn't: keep it off, and open plots with Space rp.",
  }
  vim.notify(table.concat(lines, "\n"))
end

return {
  {
    "3rd/image.nvim",
    cond = IMAGES,
    opts = {
      backend = "kitty", -- Ghostty speaks the kitty graphics protocol
      processor = "magick_cli",
      integrations = { markdown = { enabled = false } },
      max_width = 100,
      max_height = 12,
      max_height_window_percentage = math.huge,
      max_width_window_percentage = math.huge,
      window_overlap_clear_enabled = true,
    },
  },
  {
    "benlubas/molten-nvim",
    version = "^1.0.0",
    build = ":UpdateRemotePlugins",
    dependencies = IMAGES and { "3rd/image.nvim" } or {},
    ft = { "python", "markdown" },
    init = function()
      vim.g.molten_image_provider = IMAGES and "image.nvim" or "none"
      vim.g.molten_auto_image_popup = not IMAGES -- no inline images: open each plot in the image viewer
      vim.g.molten_output_win_max_height = 20
      vim.g.molten_auto_open_output = false
      vim.g.molten_virt_text_output = true -- the output shows under the cell
      vim.g.molten_virt_lines_off_by_1 = true -- below the cell's last line, past `# %%`
      vim.g.molten_wrap_output = true
      vim.g.molten_output_show_more = true
      vim.g.molten_enter_output_behavior = "open_and_enter"
    end,
    config = function()
      local map = function(lhs, rhs, desc, mode)
        vim.keymap.set(mode or "n", lhs, rhs, { silent = true, desc = desc })
      end
      map("<leader>ri", init_kernel, "Notebook: start the kernel")
      map("<leader>rk", ":MoltenInit<CR>", "Notebook: start another kernel (pick one)")
      map("<leader>rr", run_cell, "Notebook: run the cell")
      map("<leader>rr", ":<C-u>MoltenEvaluateVisual<CR>gv<Esc>", "Notebook: run the selection", "v")
      map("<leader>rn", function() run_cell(); next_cell(1) end, "Notebook: run the cell, go to the next")
      map("<leader>ra", run_all, "Notebook: run all cells")
      map("<leader>rl", ":MoltenEvaluateLine<CR>", "Notebook: run the line")
      map("<leader>ro", ":noautocmd MoltenEnterOutput<CR>", "Notebook: open the cell's output")
      map("<leader>rh", ":MoltenHideOutput<CR>", "Notebook: hide output")
      map("<leader>rd", ":MoltenDelete<CR>", "Notebook: delete the cell's output")
      map("<leader>rp", ":MoltenImagePopup<CR>", "Notebook: open the plot in a viewer")
      map("<leader>rx", ":MoltenInterrupt<CR>", "Notebook: interrupt")
      map("<leader>rR", ":MoltenRestart!<CR>", "Notebook: restart the kernel")
      map("<leader>rI", check_images, "Notebook: can this terminal show images?")
      -- outputs live in the .ipynb: load them when it opens, write them back when it's saved
      local grp = vim.api.nvim_create_augroup("notebook_outputs", { clear = true })
      vim.api.nvim_create_autocmd("BufAdd", { group = grp, pattern = "*.ipynb", callback = function()
        vim.schedule(function() pcall(vim.cmd, "MoltenImportOutput") end)
      end })
      vim.api.nvim_create_autocmd("BufWritePost", { group = grp, pattern = "*.ipynb", callback = function()
        if require("molten.status").initialized() == "Molten" then pcall(vim.cmd, "silent MoltenExportOutput!") end
      end })
    end,
  },
  {
    "GCBallesteros/jupytext.nvim",
    lazy = false, -- it must be loaded before a .ipynb is opened
    config = function()
      vim.env.PATH = VENV .. "/bin:" .. vim.env.PATH:gsub(vim.pesc(VENV .. "/bin:"), "") -- for the jupytext command
      require("jupytext").setup({ style = "percent", output_extension = "auto", force_ft = nil })
      local grp = vim.api.nvim_create_augroup("notebook_cells", { clear = true })
      vim.api.nvim_create_autocmd("BufEnter", { group = grp, pattern = "*.ipynb", callback = function(ev)
        local o = { buffer = ev.buf, silent = true }
        vim.keymap.set("n", "]]", function() next_cell(1) end, vim.tbl_extend("force", o, { desc = "Next cell" }))
        vim.keymap.set("n", "[[", function() next_cell(-1) end, vim.tbl_extend("force", o, { desc = "Previous cell" }))
        vim.keymap.set("n", "<leader>rc", function()
          local _, b = cell_range(vim.fn.line("."))
          vim.api.nvim_buf_set_lines(0, b, b, false, { "", "# %%", "" })
          vim.api.nvim_win_set_cursor(0, { b + 3, 0 })
        end, vim.tbl_extend("force", o, { desc = "Notebook: new cell below" }))
      end })
      vim.keymap.set("n", "<leader>rN", new_notebook, { desc = "Notebook: new notebook" })
    end,
  },
}
