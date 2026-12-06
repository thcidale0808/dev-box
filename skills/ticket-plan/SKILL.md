---
name: ticket-plan
description: Break a project, feature or epic into a plan of tickets and save it to ~/notes/plans/, in the format the Neovim ticket board (Space ft) reads. Use when the user asks to plan work, break something down into tickets, write or update a plan, or change ticket statuses in a plan.
---

# Ticket plan

You write a plan: a Markdown file of tickets that the user browses on a Neovim ticket board. The board shows:
- every ticket's state;
- a dependency graph built from the `Depends on` lines;
- an agent's analysis of each ticket (work, complexity, risks, refinement questions) and a chat about it.

Plans live **outside any repository**, so they never get committed: in `$TICKET_PLANS_DIR` if it's set, else `~/notes/plans/`.

## Steps

1. **Understand the goal.**
   - Read what the user gave you.
   - If the plan is about a codebase, read its code and docs: the README, the module layout, and existing plans or ADRs.
   - Ask the user only what blocks a sensible plan, one question at a time.
   - When something is merely unclear, make a reasonable assumption and write it down in the plan's **Context**. The ticket analysis turns open points into refinement questions later.
2. **Pick the file.**
   - Use `<plans dir>/<slug>.md`, with a short kebab-case slug (`billing-migration.md`). Create the folder if needed.
   - If the file already exists, **update it instead of rewriting it**: keep the ticket ids, statuses and anything the user added.
   - Never put the plan inside a repository.
3. **Write the plan** in the format below, exactly. The board's parser is strict.
4. **Validate it.** If `~/.config/tickets/board.py` exists, run:
   ```bash
   python3 ~/.config/tickets/board.py check --plan <path>
   ```
   Fix every problem it reports and run it again until it says `✓ no problems`.
5. **Report back** in a few lines:
   - the file path and how many tickets it has;
   - which tickets can start right away;
   - the longest chain of dependencies;
   - that `Space ft` in Neovim opens the board, where they pick this plan.

## Format

```markdown
---
title: Billing migration
repo: ~/code/billing
created: 2026-12-05
---

# Billing migration

## Goal

One or two sentences: what's true when the plan is done.

## Context

- Decisions already made, constraints, and assumptions you made (marked "Assumption:").
- Out of scope: what this plan deliberately doesn't do.

## Tickets

### T1 — Add the invoices table
- **Status**: todo · **Owner**: —
- **Depends on**: —
- **Files**: `src/billing/models.py`, `migrations/`
- **Do**: Create the `invoices` table with id, customer_id, amount_cents, currency, status, created_at. Add the model and a migration.
- **Accept**: the migration applies and rolls back cleanly; the model round-trips in a test; amount is never a float.

### T2 — Import invoices from the old system
- **Status**: todo · **Owner**: —
- **Depends on**: T1
- **Do**: ...
- **Accept**: ...
```

### Format rules

**Front matter**
- Between `---` lines at the very top.
- `title` is required.
- `repo` is the absolute or `~` path of the code the plan is about. With it, the board's agent reads that code when analysing tickets, and git branches named `t<n>/<name>` show tickets as in progress or in review. Leave `repo` out for plans that aren't about one codebase.
- `merge: pr`, only when the user wants every ticket to reach main through a pull request (GitHub, or a GitLab merge request): the board's Coordinator then opens and merges the PRs itself, after the user says merge, instead of fast-forwarding main locally. `merge_method:` `merge` (the default), `squash` or `rebase` picks how the PR is merged.

**Ticket headings**
- Exactly `### <ID> — <Title>`, with an em dash.
- The ID is an uppercase prefix plus a number: `T1`, `T2`, … by default, or the team's own (`PAY-12`).
- IDs are unique and never reused or renumbered, even when tickets are removed.

**Fields**
- Each field line is `- **Name**: value`. Several fields can share a line, separated by ` · `, as `Status` and `Owner` do.
- Required on every ticket: `Status`, `Depends on`, `Do`, `Accept`.
- Optional: `Owner`, `Files`, `Notes`.
- `Status` is one of `todo`, `in progress`, `in review`, `done`.
- `Depends on` is a comma-separated list of IDs, or `—`. You can add a short reason in parentheses after the IDs: `T1, T4 (needs the lock)`.

**Placement**
- Tickets come last, under `## Tickets`.
- Inside a ticket, never use a line that starts with `## ` or `### `, and never a line that is only `---`: either one ends the ticket.

## Good tickets

- **Size:** one reviewable change, about half a day to two days. Split anything bigger. A ticket the analysis would call `XL` is too big.
- **Do** is concrete: what to build and where, naming the modules, functions, tables and endpoints. It's what the board's agent reads first.
- **Accept** is a list of checkable outcomes, including error cases: "duplicate name → `TableExistsError`", not "works correctly".
- **Dependencies are only real ones.** Ticket B depends on A only if B needs A's output: its code, a table, an API. Leaving out false dependencies lets the graph show what can run in parallel. No cycles.
- **Order:** foundations first (scaffolding, data model), then features, then integration and docs. Number the tickets in roughly that order.
- **Keep each ticket short:** at most about 8 lines. It's read in a pane, next to its analysis. Longer background goes in **Context**.

## Updating a plan

- **Change a status:** edit the ticket's `Status`. Use `done` once the work is merged.
- **Add a ticket:** use the next unused ID and set its dependencies.
- **Remove a ticket:** delete its section and remove its ID from every `Depends on` line.
- Run `check` again after every change.
