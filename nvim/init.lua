-- Bootstrap lazy.nvim plugin manager
local lazypath = vim.fn.stdpath("data") .. "/lazy/lazy.nvim"
if not vim.loop.fs_stat(lazypath) then
  vim.fn.system({
    "git", "clone", "--filter=blob:none",
    "https://github.com/folke/lazy.nvim.git",
    "--branch=stable", lazypath,
  })
end
vim.opt.rtp:prepend(lazypath)

-- Basic settings
vim.g.mapleader = " "
vim.opt.number = true
vim.opt.relativenumber = true
vim.opt.tabstop = 4
vim.opt.shiftwidth = 4
vim.opt.expandtab = true
vim.opt.smartindent = true
vim.opt.termguicolors = true
vim.opt.signcolumn = "yes"
vim.opt.updatetime = 250
vim.opt.cursorline = true
vim.opt.clipboard = "unnamedplus"

-- Plugins
require("lazy").setup({
  -- Color scheme
  {
    "folke/tokyonight.nvim",
    lazy = false,
    priority = 1000,
    config = function()
      vim.cmd.colorscheme("tokyonight-night")
    end,
  },

  -- Treesitter (syntax highlighting)
  {
    "nvim-treesitter/nvim-treesitter",
    build = ":TSUpdate",
    config = function()
      require("nvim-treesitter").setup({})
      -- this branch of nvim-treesitter has no ensure_installed: install missing parsers (skips installed ones)
      require("nvim-treesitter").install({ "python", "lua", "vim", "vimdoc", "markdown", "markdown_inline" })
      vim.treesitter.language.register("python", "python")
    end,
  },

  -- LSP (cmp-nvim-lsp for capabilities)
  {
    "hrsh7th/cmp-nvim-lsp",
    config = function()
      local capabilities = require("cmp_nvim_lsp").default_capabilities()

      -- Use built-in vim.lsp.config (Neovim 0.12+)
      vim.lsp.config("pyright", {
        cmd = { "pyright-langserver", "--stdio" },
        filetypes = { "python" },
        root_markers = { "pyproject.toml", "setup.py", "setup.cfg", "requirements.txt", ".git" },
        capabilities = capabilities,
      })
      vim.lsp.enable("pyright")

      -- Keybindings when LSP attaches
      vim.api.nvim_create_autocmd("LspAttach", {
        callback = function(ev)
          local opts = { buffer = ev.buf }
          vim.keymap.set("n", "gd", vim.lsp.buf.definition, opts)
          vim.keymap.set("n", "gr", vim.lsp.buf.references, opts)
          vim.keymap.set("n", "K", vim.lsp.buf.hover, opts)
          vim.keymap.set("n", "<leader>rn", vim.lsp.buf.rename, opts)
          vim.keymap.set("n", "<leader>ca", vim.lsp.buf.code_action, opts)
          vim.keymap.set("n", "[d", vim.diagnostic.goto_prev, opts)
          vim.keymap.set("n", "]d", vim.diagnostic.goto_next, opts)
          vim.keymap.set("n", "<leader>e", vim.diagnostic.open_float, opts)
        end,
      })
    end,
  },

  -- Autocomplete
  {
    "hrsh7th/nvim-cmp",
    dependencies = {
      "hrsh7th/cmp-nvim-lsp",
      "hrsh7th/cmp-buffer",
      "hrsh7th/cmp-path",
      "L3MON4D3/LuaSnip",
      "saadparwaiz1/cmp_luasnip",
    },
    config = function()
      local cmp = require("cmp")
      local luasnip = require("luasnip")
      cmp.setup({
        snippet = {
          expand = function(args)
            luasnip.lsp_expand(args.body)
          end,
        },
        mapping = cmp.mapping.preset.insert({
          ["<C-b>"] = cmp.mapping.scroll_docs(-4),
          ["<C-f>"] = cmp.mapping.scroll_docs(4),
          ["<C-Space>"] = cmp.mapping.complete(),
          ["<C-e>"] = cmp.mapping.abort(),
          ["<CR>"] = cmp.mapping.confirm({ select = true }),
          ["<Tab>"] = cmp.mapping(function(fallback)
            if cmp.visible() then
              cmp.select_next_item()
            elseif luasnip.expand_or_jumpable() then
              luasnip.expand_or_jump()
            else
              fallback()
            end
          end, { "i", "s" }),
          ["<S-Tab>"] = cmp.mapping(function(fallback)
            if cmp.visible() then
              cmp.select_prev_item()
            elseif luasnip.jumpable(-1) then
              luasnip.jump(-1)
            else
              fallback()
            end
          end, { "i", "s" }),
        }),
        sources = cmp.config.sources({
          { name = "nvim_lsp" },
          { name = "luasnip" },
        }, {
          { name = "buffer" },
          { name = "path" },
        }),
      })
    end,
  },

  -- Debugger
  {
    "mfussenegger/nvim-dap",
    lazy = false,
    dependencies = {
      "mfussenegger/nvim-dap-python",
      "rcarriga/nvim-dap-ui",
      "nvim-neotest/nvim-nio",
    },
    config = function()
      local dap = require("dap")
      local dapui = require("dapui")
      local dap_python = require("dap-python")

      -- Use debugpy from the venv we created
      dap_python.setup(vim.fn.expand("~/.local/share/debugpy-venv/bin/python"))

      dapui.setup()

      -- Auto open/close DAP UI
      dap.listeners.after.event_initialized["dapui_config"] = function()
        dapui.open()
      end
      dap.listeners.before.event_terminated["dapui_config"] = function()
        dapui.close()
      end
      dap.listeners.before.event_exited["dapui_config"] = function()
        dapui.close()
      end

      -- Debug keybindings
      vim.keymap.set("n", "<leader>db", dap.toggle_breakpoint, { desc = "Toggle breakpoint" })
      vim.keymap.set("n", "<leader>dc", dap.continue, { desc = "Continue/Start debugging" })
      vim.keymap.set("n", "<leader>do", dap.step_over, { desc = "Step over" })
      vim.keymap.set("n", "<leader>di", dap.step_into, { desc = "Step into" })
      vim.keymap.set("n", "<leader>dO", dap.step_out, { desc = "Step out" })
      vim.keymap.set("n", "<leader>dr", dap.repl.open, { desc = "Open REPL" })
      vim.keymap.set("n", "<leader>dt", dapui.toggle, { desc = "Toggle DAP UI" })
      vim.keymap.set("n", "<leader>dm", dap_python.test_method, { desc = "Debug test method" })
      vim.keymap.set("n", "<leader>dk", dap_python.test_class, { desc = "Debug test class" })

      -- Use pytest as the test runner
      dap_python.test_runner = "pytest"
    end,
  },

  -- Status line
  {
    "nvim-lualine/lualine.nvim",
    config = function()
      require("lualine").setup({
        options = { theme = "tokyonight" },
      })
    end,
  },

  -- File explorer
  {
    "nvim-tree/nvim-tree.lua",
    dependencies = { "nvim-tree/nvim-web-devicons" },
    config = function()
      require("nvim-tree").setup()
      vim.keymap.set("n", "<leader>t", ":NvimTreeToggle<CR>", { desc = "Toggle file tree" })
    end,
  },

  -- Fuzzy finder
  {
    "nvim-telescope/telescope.nvim",
    dependencies = { "nvim-lua/plenary.nvim" },
    config = function()
      local builtin = require("telescope.builtin")
      vim.keymap.set("n", "<leader>ff", builtin.find_files, { desc = "Find files" })
      vim.keymap.set("n", "<leader>fg", builtin.live_grep, { desc = "Live grep" })
      vim.keymap.set("n", "<leader>fb", builtin.buffers, { desc = "Find buffers" })
      vim.keymap.set("n", "<leader>gb", builtin.git_branches, { desc = "Git branches (switch)" })
      vim.keymap.set("n", "<leader>gc", builtin.git_commits, { desc = "Git commits" })
      vim.keymap.set("n", "<leader>gs", builtin.git_status, { desc = "Git status (changed files)" })
      -- Tickets from docs/PLAN.md (lua/tickets.lua)
      vim.keymap.set("n", "<leader>ft", function() require("ticket_board").open() end, { desc = "Ticket board" })
      vim.keymap.set("n", "<leader>fT", function() require("tickets").graph() end, { desc = "Ticket dependency graph" })
      -- PR reviews from ~/notes/pr-reviews (lua/pr_board.lua, written by the pr-review skill)
      vim.keymap.set("n", "<leader>fp", function() require("pr_board").open() end, { desc = "PR review board" })
      -- research an idea into a plan, from ~/notes/research (lua/research_board.lua, the research skill)
      vim.keymap.set("n", "<leader>fr", function() require("research_board").open() end, { desc = "Research board" })
      -- investigate data in ClickHouse with an analyst agent, from ~/notes/data (lua/data_board.lua)
      vim.keymap.set("n", "<leader>fd", function() require("data_board").open() end, { desc = "Data board" })
    end,
  },

  -- Git: change markers in the sign column, hunk preview/reset, blame
  {
    "lewis6991/gitsigns.nvim",
    config = function()
      require("gitsigns").setup({
        on_attach = function(bufnr)
          local gs = require("gitsigns")
          local function map(lhs, rhs, desc)
            vim.keymap.set("n", lhs, rhs, { buffer = bufnr, desc = desc })
          end
          map("]h", function() gs.nav_hunk("next") end, "Next git hunk")
          map("[h", function() gs.nav_hunk("prev") end, "Previous git hunk")
          map("<leader>hp", gs.preview_hunk, "Preview hunk")
          map("<leader>hr", gs.reset_hunk, "Reset (undo) hunk")
          map("<leader>hs", gs.stage_hunk, "Stage hunk")
          map("<leader>hb", function() gs.blame_line({ full = true }) end, "Blame line")
        end,
      })
    end,
  },

  -- Git: review diffs and history
  {
    "sindrets/diffview.nvim",
    config = function()
      require("diffview").setup()
      vim.keymap.set("n", "<leader>gd", ":DiffviewOpen<CR>", { desc = "Diff view (uncommitted changes)" })
      vim.keymap.set("n", "<leader>gh", ":DiffviewFileHistory<CR>", { desc = "Repo commit history" })
      vim.keymap.set("n", "<leader>gf", ":DiffviewFileHistory %<CR>", { desc = "Current file history" })
      vim.keymap.set("n", "<leader>gq", ":DiffviewClose<CR>", { desc = "Close diff view" })
    end,
  },

  -- Git: lazygit in a floating window
  {
    "kdheepak/lazygit.nvim",
    dependencies = { "nvim-lua/plenary.nvim" },
    cmd = { "LazyGit", "LazyGitCurrentFile", "LazyGitFilter" },
    keys = {
      { "<leader>gg", "<cmd>LazyGit<CR>", desc = "LazyGit" },
    },
  },

  -- Markdown: render headings, lists, tables, code blocks in the buffer
  {
    "MeanderingProgrammer/render-markdown.nvim",
    dependencies = { "nvim-tree/nvim-web-devicons" },
    ft = { "markdown" },
    opts = {},
    keys = {
      { "<leader>m", "<cmd>RenderMarkdown toggle<CR>", desc = "Toggle Markdown rendering" },
    },
  },

  -- Formatting: ruff for Python, on save and with <leader>cf
  {
    "stevearc/conform.nvim",
    event = { "BufWritePre" },
    cmd = { "ConformInfo" },
    keys = {
      { "<leader>cf", function() require("conform").format({ async = true }) end, desc = "Format file" },
    },
    config = function()
      -- Prefer the project's .venv/bin/ruff (matches its pinned version), else ruff on PATH
      local function ruff(_, ctx)
        local root = vim.fs.root(ctx.dirname, { ".venv" })
        local venv_ruff = root and (root .. "/.venv/bin/ruff")
        if venv_ruff and vim.fn.executable(venv_ruff) == 1 then
          return venv_ruff
        end
        return "ruff"
      end
      require("conform").setup({
        formatters_by_ft = {
          python = { "ruff_organize_imports", "ruff_format" },
        },
        formatters = {
          ruff_format = { command = ruff },
          ruff_organize_imports = { command = ruff },
        },
        format_on_save = function()
          if vim.g.disable_autoformat then return end
          return { timeout_ms = 2000, lsp_format = "fallback" }
        end,
      })
      vim.api.nvim_create_user_command("FormatToggle", function()
        vim.g.disable_autoformat = not vim.g.disable_autoformat
        vim.notify("Format on save " .. (vim.g.disable_autoformat and "off" or "on"))
      end, { desc = "Toggle format on save" })
    end,
  },

  -- Git: worktrees (switch/create via Telescope)
  {
    "polarmutex/git-worktree.nvim",
    version = "^2",
    dependencies = { "nvim-lua/plenary.nvim", "nvim-telescope/telescope.nvim" },
    config = function()
      local Hooks = require("git-worktree.hooks")
      Hooks.register(Hooks.type.SWITCH, function(path, prev_path)
        Hooks.builtins.update_current_buffer_on_switch(path, prev_path)
        -- Point the file tree at the new worktree
        local ok, api = pcall(require, "nvim-tree.api")
        if ok then api.tree.change_root(path) end
        vim.notify("Switched worktree: " .. path)
      end)

      local telescope = require("telescope")
      telescope.load_extension("git_worktree")
      vim.keymap.set("n", "<leader>gw", function()
        telescope.extensions.git_worktree.git_worktree()
      end, { desc = "Git worktrees (switch)" })
      vim.keymap.set("n", "<leader>gW", function()
        telescope.extensions.git_worktree.create_git_worktree()
      end, { desc = "Create git worktree" })
    end,
  },

  -- Notebooks: .ipynb as Python with `# %%` cells, run in a Jupyter kernel (Space r…); lua/plugins/notebook.lua
  { import = "plugins.notebook" },
})
