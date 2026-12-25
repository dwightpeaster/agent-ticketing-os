# Storage Schema

## Authority

- `.tickets/tickets/*.md` files are canonical.
- `.tickets/REGISTRY.json` is a generated index and may be rebuilt.
- `BOARD.md`, `BACKLOG.md`, `CHANGELOG.md`, and sprint reports are generated views.
- `.tickets/config.json` is authoritative configuration.

Never repair a ticket by editing the registry. Edit the canonical ticket or use the command engine, then run `render`.

## Ticket Metadata

Each ticket begins with JSON metadata between `---` delimiters. Required fields are `id`, `title`, `type`, `status`, `priority`, `area`, `created`, and `updated`. Lists such as `labels`, `depends_on`, and `blocks` are JSON arrays.

Optional fields are omitted when empty or set to their normal defaults. The parser supplies `owner: agent`, `risk: medium`, `source: agent`, empty lists, and an empty external-id map in memory, so agents do not need to repeat them in every ticket.

Optional `external_ids` map tracker providers to stable external record ids. Update them through `edit --external-id provider=id`; do not store tracker credentials or tokens.

Required narrative sections are Context, Acceptance Criteria, Implementation Notes, Validation Plan, Validation Evidence, Agent Handoff, Activity Log, and Closure.

## Schema And Migration

Configuration and registry files carry `schema_version`. Version 0.5.0 continues to use schema 2. The installer migrates supported schema-1 repositories after writing a backup under `.tickets/backups/`. Use `migrate --dry-run` to inspect an upgrade without changing files.

Unknown newer schemas must be refused rather than guessed at.

## IDs And Links

- IDs use the configured prefix and a monotonically increasing number.
- IDs are allocated while holding the repository ticket lock.
- Never reuse a closed ticket id.
- Dependencies must point to existing tickets and must not form cycles.
- An actionable dependency is satisfied only when the dependency ticket is `done`.

## Tracker-only repositories

Set `operating.managed_agent_instructions` to `false` when the repository owns its agent instructions. Install and uninstall leave both instruction files untouched. An enabled external-primary project without local tickets, an active sprint, a registry or a view manifest can stay board-free. The first local ticket or sprint starts normal view generation.

## Ticket metadata and recovery

Ticket files can carry scope paths, rollback, external UUIDs, tracker observations, per-check evidence and a handoff checkpoint. The older 0.4.0 engine may drop these keys. Upgrade all clients that write to the same tickets.

`.tickets/views.json` stores generated file fingerprints. `.tickets/operating.json` stores guide ownership. Generated registry entries omit detailed validation and checkpoint bodies. Git repositories cache parsed data in their common Git directory for advisory reads. Writes and health checks always read Markdown. Shared claims and ticket counters live in the common Git directory or, outside Git, in the ignored local coordination folder.

Install previews simulate the actual installer using copies of managed inputs. A schema-1 migration validates the combined set before changing the schema and saves the old configuration, registry and tickets. A failed command rolls back its journaled file writes. This does not guarantee crash recovery across power loss. Keep repository backups.

Use `###` headings inside canonical sections. Duplicate sections and unsupported headings are rejected before CLI writes. To restore a malformed file, use `ticketctl recover T-0001-name.md --from-file corrected.md` and inspect the preview. Add `--apply` to preserve the damaged file under backups and install the corrected copy. Never use a stale registry as a replacement for the ticket body.

New tickets also receive a stable UUID in `uid`. The readable ticket number remains the primary reference in dependency links. Use the UUID for unambiguous lookup or imports. Independently created clones can still need manual reconciliation of equal display numbers.
