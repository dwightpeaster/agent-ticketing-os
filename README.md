# Agent Ticketing OS

A local ticketing plugin for Codex and Claude Code. Keep work in Markdown alongside your code, link Linear issues and leave a clear next action for the next session. Python 3.10+ and the standard library are enough for the engine. Git enables shared claims across worktrees and source-aware validation.

## Install this checkout

On macOS or Linux, run the installer from this checkout for the clients you use.

```sh
python3 install.py --codex --claude --dry-run
python3 install.py --codex --claude
```

Use `--replace-marketplace` to switch an existing marketplace registration to this checkout. The installer backs up settings and verifies each selected plugin. Run without client flags for the CLI alone. The launcher in `~/.local/bin` uses this checkout, so keep it in place and add that directory to PATH. Rerun after changing the plugin, then restart Codex or run `/reload-plugins` in Claude Code.

### Upgrading from 0.4.0

Update all clients that write to the same tickets before using the new fields. Version 0.4.0 can discard validation details, handoffs and other metadata when it saves a ticket. Version 0.5.0 keeps schema 2. After updating the plugin, repeat project setup in each repository.

## Set up a project

In the target repository invoke `$agent-ticketing-os` in Codex or `/agent-ticketing-os:agent-ticketing-os` in Claude Code. For a manual preview and setup, run the following.

```sh
ticketctl install --dry-run
ticketctl install
ticketctl doctor
ticketctl context --brief
```

Use `install --profile guarded` for enforced readiness and closure, `--operating extended` for optional guides or `--local-views` to ignore newly generated local views in Git. Already tracked files stay tracked. Reinstalling preserves the selected operating profile and customized guides. See [storage and recovery](plugins/agent-ticketing-os/references/schema.md).

## Use Linear

Ask your agent to configure the team's tracker and source of truth. For example, “Use Linear as the planning system for team ENG.” To configure that policy and link an existing ticket directly, run the following.

```sh
ticketctl tracker-setup --provider linear --mode external-primary --team ENG
ticketctl edit T-0001 --external-id linear=ENG-42
ticketctl linear
ticketctl context ENG-42
```

The agent uses the connected tracker for live work. The CLI shows local state and can preview issue snapshots with `reconcile --input issues.json`. Only explicitly selected local fields can be applied after preview. There is no background sync. See [Linear reconciliation](plugins/agent-ticketing-os/references/tracker-setup.md).

## Daily work

Ask “What can I start?”, “What changed since the last handoff?” or “Is ENG-42 ready to close?” The following examples assume an existing ready ticket.

```sh
ticketctl recommend
ticketctl context --next
ticketctl move ENG-42 in_progress --agent backend
ticketctl validate ENG-42 --criterion 1 --run python3 -m unittest
ticketctl move ENG-42 review
ticketctl review ENG-42 --base main
ticketctl handoff ENG-42 --next "Verify retries" --risk "Double submit"
ticketctl resume ENG-42
```

Put engine options before `--run`. Command arguments become evidence. Keep credentials out of arguments. Use `--result` for manually observed checks. Reopening resets eligibility while retaining history. Guarded closure checks current results and unfinished dependencies. See [workflow](plugins/agent-ticketing-os/references/workflow.md).

Use `recommend --parallel 3` to suggest up to three unclaimed ready tickets with complete requirements and distinct declared files. Check shared interfaces and live Linear blockers separately. The command does not launch agents or claim work.

For a PR, run `review ENG-42 --head FULL_SHA --base origin/main` using the actual PR head and current target ref. This requires a clean checkout at that commit. Omitting the base with `--head` shows the last commit. Review effort is advisory. Check returned issues, CI and approvals separately.

Use `claims` to inspect shared ownership. File overlap uses exact paths declared with `--files`. Independent clones do not share a claim ledger. The [sprint commands](plugins/agent-ticketing-os/references/sprints.md) can restrict selection to the current goal.

Run `python3 -m unittest discover -s tests -v` from this checkout for the offline regression suite.
