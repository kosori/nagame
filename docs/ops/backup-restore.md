# Backup & restore runbook (#14)

## What is backed up

Nightly, in this order (`scripts/backup.sh`):

1. `pg_dump -Fc` — consistent snapshot first, so the dump and the library in
   one restic snapshot describe the same moment.
2. The library directory (`LIBRARY_PATH`): originals, derivatives, `meta.json`
   sidecars (truth — kept), `library.json`, and `ai/` sidecars (truth — kept).
   Only caches are excluded (`*/.cache`, `*/__pycache__`).
3. Retention: `restic forget --keep-daily 7 --keep-weekly 4 --keep-monthly 6 --prune`.

The models volume is **not** backed up: models are registry-pinned (name +
revision + SHA-256) and re-downloadable, verified by checksum at load. Targets:
RPO 24h / RTO 2h.

## B2 (offsite) setup — one-step swap

All mechanics below were proven against a local file restic repository.
Pointing at Backblaze B2 is an env change only — no script changes:

1. Create a B2 bucket + application key (S3-compatible credentials).
   **External dependency: B2 account existence is UNCONFIRMED by the owner**
   (flagged in the spec grill). Until the account/key exists, the offsite
   half of the gate below cannot be satisfied.
2. In the VPS `.env` (600):
   - `RESTIC_REPOSITORY=s3:https://s3.<region>.backblazeb2.com/<bucket>`
   - `AWS_ACCESS_KEY_ID=...`, `AWS_SECRET_ACCESS_KEY=...`,
     `AWS_DEFAULT_REGION=<region>`
   - `RESTIC_PASSWORD_FILE=/path/to/restic-password` (chmod 600) — and store
     the same password in a password manager. Never only on the VPS.
3. `restic init` runs automatically on first backup; verify with
   `restic snapshots` after the first nightly run.

## Nightly job (example units — not installed by this repo)

```ini
# /etc/systemd/system/nagame-backup.service
[Unit]
Description=nagame nightly restic backup
After=docker.service

[Service]
Type=oneshot
WorkingDirectory=/opt/nagame
EnvironmentFile=/opt/nagame/.env
ExecStart=/usr/bin/bash scripts/backup.sh
```

```ini
# /etc/systemd/system/nagame-backup.timer
[Unit]
Description=nightly nagame backup

[Timer]
OnCalendar=daily
Persistent=true

[Install]
WantedBy=timers.target
```

Cron equivalent: `15 3 * * * cd /opt/nagame && . ./.env && bash scripts/backup.sh`.

Dry-run (prints the plan, touches nothing): `DRY_RUN=1 bash scripts/backup.sh`
with `LIBRARY_PATH` set.

## Restore drill

`scripts/restore-drill.sh` performs, in order: restic restore of the latest
snapshot → scratch Postgres → `pg_restore` (MODE=dump) **or** Alembic head +
`rebuild-index` (MODE=rebuild) → Alembic upgrade head → verify Item count
(`meta.json` count vs `items` rows) + sample SHA-256. It is timed against the
RTO 2h target and writes `drill-result.json` under `DRILL_DIR`.

```
RESTIC_REPOSITORY=... RESTIC_PASSWORD_FILE=... MODE=dump bash scripts/restore-drill.sh
RESTIC_REPOSITORY=... RESTIC_PASSWORD_FILE=... MODE=rebuild bash scripts/restore-drill.sh
```

Both modes must pass; dump is the primary path, rebuild is the
files-only fallback that proves Postgres is expendable.

## Drill record 2026-12-12 (local file repository)

Seed: 4 Items (3 generated PNGs + 1 txt) imported through the real ingest
CLI into a scratch library/DB; backup taken with `scripts/backup.sh`
(DB_CONTAINER mode); seed container then deleted before restoring.

| mode    | total | phases (s)                                          | items meta=db | sample SHA-256         |
| ------- | ----- | --------------------------------------------------- | ------------- | ---------------------- |
| dump    | 8s    | files 1, pg 3, restore 1, alembic 2, verify 1       | 4 = 4         | ok (`1790c45b…b83550`) |
| rebuild | 19s   | files 1, pg 4, alembic 7, rebuild-index 6, verify 1 | 4 = 4         | ok (same)              |

Within RTO 2h by two orders of magnitude — at seed scale. A full-corpus
timed drill is still required before the gate lifts (restic throughput over
B2 at real corpus size is the unknown).

## Gate: no real imports before the drill passes

- [x] Mechanics proven locally: snapshot restorable end-to-end (files →
      dump-or-rebuild → Alembic head → verified counts/hashes), 2026-12-12.
- [ ] **Pending: the same drill passing against the offsite (B2) target.**
      B2 account existence is unconfirmed by the owner; this step is blocked
      on the account + application key. Do not fake it with the local repo.
- [ ] Full-corpus timed drill against B2 recorded vs RTO 2h, filed next to
      this runbook.

**No real files are imported until the offsite drill passes.** The real-import
checklist must reference the passing offsite drill record by date.
