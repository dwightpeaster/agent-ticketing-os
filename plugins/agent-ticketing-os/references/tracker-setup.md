# Linear and tracker reconciliation

## Authority

- In `external-primary` mode the tracker owns planning, priority, assignment and collaboration. Local records hold implementation evidence, context and handoff. A local work recommendation cannot establish live tracker availability.
- In `hybrid` mode the tracker owns assignment and stakeholder discussion. Markdown owns implementation detail and local progress.
- In `local-primary` mode the tracker mirrors planning. Never push changes without authorization.

Use the repository's configured mode. On first setup, select a mode and scope with the user.

```sh
ticketctl tracker-setup --provider linear --mode external-primary --team ENG --external-project "Payments" --state "QA Review=review"
ticketctl linear
ticketctl edit T-0001 --external-id linear=ENG-42
ticketctl context linear:ENG-42
```

Use a team key or exact name. For bulk imports, scope connector results to that team and project. Verify the issue's team, project, relations, status definitions and assignment in Linear. When a key changes teams, reconcile scope before importing it again.

## Compare

Request fields id, uuid, title, status, statusType, priority, assignee, team, project, projectId, cycleId and updatedAt. Avoid descriptions, comments, emails and attachments in snapshots. Read discussion separately if needed for a decision. Follow pagination until complete. Pass a single issue, a JSON array or an object containing issues and hasNextPage through stdin or a private temporary file.

```sh
ticketctl reconcile --input snapshot.json --json
ticketctl reconcile --input snapshot.json --ids ENG-42 --fields title,owner,priority --apply APPROVAL_HASH
ticketctl reconcile --input snapshot.json --ids ENG-43 --import-new --apply APPROVAL_HASH
```

Review the exact preview with the user before resolving conflicts. The hash binds the snapshot differences, configuration and local tickets. Fetch fresh records before application. A hash identifies a preview and does not grant permission. Only selected fields with remote authority may change. Imports start in inbox. A title match requires manual linking. Keys and UUIDs must agree. Applying a snapshot updates the local identity and last observation. It never edits the service. Preserve the branch and verification history when a remote issue changes.

Linear priorities 1 through 4 map to P0 through P3. Zero is explicitly unprioritized and leaves an existing local priority intact. Imported tickets use local defaults when unset. Triage maps to inbox, Todo to ready, In Progress to in_progress, In Review to review, Done to done, and Canceled or Duplicate to wont_do. Verify custom statuses before acting. Local closures require evidence even when the tracker already says Done. Record canceled and duplicate reasons separately. Local blocked work can use a Linear blocking relation if the team has no Blocked status.

For GitHub, Jira or custom connectors use `--provider`, normalize records to key, title, assignee, status and priority, and supply team-specific `--state` mappings. Recheck the live revision before any authorized external action. Summarize changed fields, test results, remaining risks and next owner. Do not copy raw work logs, credentials or private data.
