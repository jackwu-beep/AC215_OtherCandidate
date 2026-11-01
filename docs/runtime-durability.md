# Local runtime history, backup and worker recovery

Implemented November 1, 2026. The running application source is
`cd160764b56029d3452a49e74dbd0111da481388`. See the
[acceptance record](evidence/runtime-durability-20261101.json).

## Where the data lives

The current acceptance deployment stores SQLite and attachments in Docker volume
`ibb-ms3-durability-runtime`, mounted at `/app/runtime` in API, worker and
maintenance containers. The database is `/app/runtime/tracking.sqlite3`;
original bytes are `/app/runtime/attachments/`. This is local Docker storage,
not PostgreSQL or GCS. Runtime SQLite has been moved off the macOS shared bind
directory; this removes cross-filesystem sharing from the live database path,
but does not establish the historical SIGBUS cause.

Automatic backups are ordinary private folders under
`test/output/runtime-durability-20261101/automatic-backups/` on the host.
An independently restored database is under
`test/output/runtime-durability-20261101/restored-validation/`.
The previous bind directory and pre-change backups remain preserved. The old
`ms3-observability-20261101/runtime/` is historical and is no longer the live database.

For the main trial configuration the equivalent Docker volumes are
`<project>_tracking_data` and `<project>_runtime_backups`. The trial launcher
prepares their ownership for the configured local user. These are local backups
on the same computer, not off-site protection against loss of that computer.

## Full saved states and shared model inputs

Each distinct state committed through the investigation repository writes an
immutable, numbered snapshot in the same database transaction. Sequence numbers
advance even when several planning states share one input revision. Re-saving
identical state does not add another snapshot; rolled-back transactions leave
neither a state change nor a snapshot. Historical tasks receive one explicitly
labelled `baseline_on_upgrade`; missing past states are not reconstructed.

Snapshots and new model request inputs use content-addressed JSON in
`research_payloads`. Repeated structures share references; hashes are checked
when expanding them. Original model outputs stay intact in request receipts.
The trace API expands references back into the exact request messages/config.
Existing inline receipts remain readable without rewriting old evidence.
This reduces repeated storage, **not the prompt or token count sent to a model**.
The source fixtures, gold, scorer and model prompts were not changed.

Read-only endpoints:

```text
GET /investigations/{case_id}/snapshots
GET /investigations/{case_id}/snapshots/{sequence}
GET /investigations/{case_id}/trace
GET /runtime/status
```

SQLite-to-PostgreSQL migration copies snapshots and shared payloads. Real
PostgreSQL tests check JSONB readback, exact history and model message expansion.
This does not demonstrate a deployed PostgreSQL service or automated PG backups.

## Backup and retention policy

An independent maintenance container runs every five seconds and backs up on
startup and every hour. It uses SQLite's online backup API, including WAL state,
instead of copying a live database file. It copies attachment originals and
existing local provider-budget databases and buyer-token file, if present.
Folders are private; backup files are mode 0600. No secret values are logged.
File hashes, SQLite integrity, referenced originals and shared JSON references
are verified before the completed backup directory becomes visible. Partial
backups cannot be selected as completed backups.

The backup is consistent per database, not a distributed transaction across the
case database, budget database and OAuth file. Restoration therefore starts with
`RECOVERY_HOLD`; no worker model or messaging execution is allowed until a
deliberate operational review. Unknown prior sends must not be blindly retried.
The policy requires a new restore directory and never overwrites live data.

| Content | Policy |
|---|---|
| Original evidence, model outputs, case snapshots, message authorization/receipts | Preserve; no automatic deletion |
| Existing historical acceptance evidence | Excluded from automatic cleanup |
| New managed backups | Older than 14 days are eligible; always retain at least the newest three verified backups |
| Backup containing `PINNED` | Preserve regardless of age |
| Invalid, unknown-format, symlinked or incomplete backup | Not automatically deleted |
| Docker stdout/stderr | Per-container `json-file`, 10 MB × 3 files |
| Local alert file | 5 MB × 5 files, including current file |

Cleanup defaults to a preview on the CLI. The maintenance deployment enables
pruning only in its dedicated managed-backup root. It does not prune database
rows, shared JSON nodes, attachment originals or old test/report directories.
Backup failures are recorded and retried after five minutes without altering
live data. Automatic PostgreSQL backup is explicitly unsupported and reported
as a failure; use a separately configured native PG backup workflow.

The module is included in the API image:

```sh
python -m inspectbeforebuy_api.runtime_maintenance backup --root /app/runtime --backups /app/backups
python -m inspectbeforebuy_api.runtime_maintenance verify --source /path/to/backup
python -m inspectbeforebuy_api.runtime_maintenance restore --source /path/to/backup --destination /new/private/runtime
python -m inspectbeforebuy_api.runtime_maintenance retention --backups /app/backups
python -m inspectbeforebuy_api.runtime_maintenance retention --backups /app/backups --apply
```

Recovery hold has no automatic release. Before removing its marker through an
authorized operational action, review code compatibility, case state, remaining
provider allowance and all unknown inbox/outbox outcomes. A restored copy is not
automatically a replacement for the running workspace.

## Worker failure and alerts

Worker uses an init process, native fault stack capture and `restart:
unless-stopped`. A genuine application crash can restart automatically. An
intentional Docker stop remains stopped. Heartbeats include an instance identity
and status, written atomically into `/app/runtime/health/worker.json`.

The independent maintenance container detects missing/stale heartbeats after
75 seconds, graceful stop immediately on its next scan, and changed instance
identity after restart. It appends deduplicated transitions to
`/app/runtime/health/alerts.jsonl`, emits events on its own stdout, and records
backup/monitor status in `/app/runtime/health/maintenance.json`.
The App polls status every five seconds and displays a visible worker-unavailable
or backup warning while preserving access to saved results. API computes worker
health directly too, so a stale maintenance process is not reported as healthy.
Worker and maintenance have Docker health checks; startup/restart and liveness
are distinct from successful task execution.

These are local persistent alerts and an application banner. No email, SMS,
Slack notification, external host monitor or cloud alarm was configured. If all
Docker services or the host stop together, an external monitor is still needed.

## What was actually tested

- Full shared suite: 722 run, 721 passed, one user-deferred photo4 skip; includes
  eight real temporary PostgreSQL tests. API service 6/6; App 25/25.
- Twenty-six new durability tests: snapshot ordering/rollback/upgrade,
  lossless shared context, corruption, live WAL with an uncommitted writer,
  partial-copy failure, private files/budgets, fresh restore and recovery hold,
  concurrent backup, retention pins/minimum count, alert dedup/rotation, and
  first-launch maintenance image/volume preparation.
- Three application API/worker journeys still pass with deterministic simulated
  sellers and model responses. No new provider requests or real seller sends.
- Migration preserved all 12 pre-existing cases and their traces/messages.
  The later backup restored all 15 cases and 41 saved states.
- Genuine SIGBUS delivered to the Python application process, followed by a
  distinct healthy worker instance and a Docker automatic-restart observation.
  Deliberate stop then produced a persistent alert and visible browser warning;
  start restored health without changing the 15 cases, traces or messages.
- Real Docker log rotation was probed with a separate no-network fixture
  container using small limits; deployed 10 MB × 3 settings were inspected.
- Original 24-case rules regression and 24-case semantic replay pass; the replay
  uses historical responses, not fresh model inference.

The first fault harness incorrectly targeted the container entry process with
Docker kill, which also affected manual-stop behavior. It was corrected to
signal the Python child and to wait for a new instance heartbeat, not a stale
heartbeat from the previous process. Automatic restart counts are captured
before the later deliberate stop/start resets that counter. Earlier failed
evidence directories remain preserved rather than overwritten.

The historical exit 135 had no native stack and was not OOM-marked. Its original
native fault cause remains unknown. These changes and tests establish recovery,
visibility, backups and future diagnostics; they do not prove elimination of
every possible native SIGBUS source.
