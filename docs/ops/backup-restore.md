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

## B2 (offsite) setup — owner credential checklist (#44 PREP, finalized)

All mechanics below were proven against a local file restic repository.
Pointing at Backblaze B2 is an env change only — no script changes.
**Status: BLOCKED on the owner.** B2 account existence is unconfirmed, so
no B2 backup/drill has run; do not fake it with the local repo. The owner
works through this checklist once (~30 min); everything after it is agent
execution (see "At scale against B2" under Restore drill below).

1. **Confirm the B2 account exists.** Owner logs in at backblaze.com. If
   there is no account, create one first — nothing below works without it.
2. **Create a private bucket.** B2 console → Buckets → Create a Bucket:
   name it (e.g. `nagame-backups`), type **Private** (never Public).
   **Record the bucket's region** from the bucket details page (the
   `s3.<region>.backblazeb2.com` host shown there, e.g. `us-west-004`) —
   use that exact region endpoint; do not guess it from account defaults.
3. **Create a bucket-scoped application key (not the master key).**
   B2 console → Application Keys → Add a New Application Key:
   - name: e.g. `nagame-backup`;
   - bucket: select **only** the bucket from step 2 (single-bucket scope);
   - capabilities: the bucket-scoped defaults (list/read/write/delete
     files on that bucket — `forget --prune` needs delete).
   Copy the shown-once `keyID` (= `AWS_ACCESS_KEY_ID`) and
   `applicationKey` (= `AWS_SECRET_ACCESS_KEY`) straight into the VPS
   `.env` step 5. **Never use the master application key** (account-wide).
4. **Restic repository password — manager first, then the VPS file.**
   Generate a long random password (`openssl rand -hex 32`, or a strong
   passphrase). Store it in the password manager **first** (e.g. an entry
   named `nagame restic repository`), then write the same value to the VPS
   file `/opt/nagame/.restic-password` (adjust the path if the checkout
   lives elsewhere; it must be the path named in step 5), `chmod 600`.
   Never let the VPS hold the only copy. Lose this password = lose the
   backups. **Test-unlock:** after the first backup (step 6), prove the
   manager copy opens the repo — on the VPS (where the B2 `.env` lives),
   write the manager password into a temp file (mode 600, never
   printed/committed/logged), run
   `RESTIC_PASSWORD_FILE=<temp> restic snapshots` with the B2 repo envs;
   it must list the snapshot. Then overwrite/delete the temp file.
5. **Values into the VPS `.env`** (repo root, `chmod 600`, gitignored —
   names are exactly what `scripts/backup.sh` reads):

   | `.env` name              | Value                                                       |
   | ------------------------ | ----------------------------------------------------------- |
   | `RESTIC_REPOSITORY`      | `s3:https://s3.<region>.backblazeb2.com/<bucket>` (step 2)  |
   | `AWS_ACCESS_KEY_ID`      | bucket-scoped keyID (step 3)                                |
   | `AWS_SECRET_ACCESS_KEY`  | bucket-scoped applicationKey (step 3)                       |
   | `AWS_DEFAULT_REGION`     | bucket region (step 2)                                      |
   | `RESTIC_PASSWORD_FILE`   | `/opt/nagame/.restic-password` (step 4)                     |

   `COMPOSE_FILE` and `LIBRARY_PATH` are **not** set here: the systemd unit
   sets `COMPOSE_FILE=infra/compose.yaml`, and `LIBRARY_PATH` stays the
   container path — `backup.sh` resolves the host mountpoint (below).
6. `restic init` runs automatically on the first backup; verify with
   `restic snapshots` after it (and the test-unlock in step 4).

## Restic binary — pin + checksum (install on the VPS before first run)

Pinned: **restic 0.20.0** (checked against upstream `releases/latest`
2026-12-13). The VPS is aarch64 → asset `restic_0.20.0_linux_arm64.bz2`,
SHA-256 `1188daded239bccb5952a01d2ad33e77a0d3dc34f9d9fc1e7fdda618d44938ef`.
Do not use an unpinned distro package on the VPS; fetch upstream and verify
against the release's own `SHA256SUMS` (the copy above is a cross-check,
not a substitute):

```bash
uname -m   # aarch64 -> linux_arm64 asset; x86_64 -> linux_amd64 asset
cd /tmp
curl -fsSLO https://github.com/restic/restic/releases/download/v0.20.0/restic_0.20.0_linux_arm64.bz2
curl -fsSLO https://github.com/restic/restic/releases/download/v0.20.0/SHA256SUMS
grep linux_arm64 SHA256SUMS | sha256sum -c    # must print: ...: OK
bzip2 -d restic_0.20.0_linux_arm64.bz2
install -m 0755 restic_0.20.0_linux_arm64 /usr/local/bin/restic
restic version    # must print 0.20.0
```

(For `x86_64` hosts the `linux_amd64` asset's SHA-256 is
`0ccd9fa7885074a24603b051e01bf9bd8b5e45d6a1791e9d9887e9e9372107f7` — still
verify with `sha256sum -c`.) Bumping the pin = one PR updating version +
checksum here, then re-prove the local file-repo mechanics (record below)
before the next production backup. This binary is **not** installed by
this ticket — installation is a VPS step in the sequence below.

## Nightly job (example units — not installed by this repo)

`/opt/nagame` below is the **VPS checkout path** — replace it with the
actual repo root on the VPS everywhere (unit, `.env`, password file) if it
differs. `WorkingDirectory` + `COMPOSE_FILE` are load-bearing: without
`DB_CONTAINER` or `COMPOSE_FILE`, `backup.sh` cannot pg_dump the compose
`db` service (it now defaults to `infra/compose.yaml` and logs the choice,
but the unit sets it explicitly so the intent is visible in the unit).

```ini
# /etc/systemd/system/nagame-backup.service
[Unit]
Description=nagame nightly restic backup
After=docker.service

[Service]
Type=oneshot
WorkingDirectory=/opt/nagame
EnvironmentFile=/opt/nagame/.env
Environment=COMPOSE_FILE=infra/compose.yaml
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

Install/enable: `systemctl daemon-reload && systemctl enable --now
nagame-backup.timer`, then `systemctl list-timers nagame-backup.timer` and
a manual first run `systemctl start nagame-backup.service` +
`journalctl -u nagame-backup` (the log must show the resolved library host
path + volume and the DB source).

`.env` carries `LIBRARY_PATH=/var/lib/nagame/library` (the container path,
also forced inside compose). On the host that path usually does not exist,
so `backup.sh` resolves the library volume's host mountpoint via
`docker volume inspect` — volume `$VOLUME_NAME`, else `<compose project>_library`
(project from `COMPOSE_FILE`'s top-level `name:`), else `nagame_library` —
and **logs the resolved path and volume**; it never guesses silently. A
`LIBRARY_PATH` that already exists on the host is used as-is.

Cron equivalent: `15 3 * * * cd /opt/nagame && COMPOSE_FILE=infra/compose.yaml bash -c '. ./.env; bash scripts/backup.sh'`.

Dry-run (prints the plan — DB source, resolved library path/volume,
restic commands — and touches nothing, creates no workdir):
`DRY_RUN=1 bash scripts/backup.sh`. With the container `LIBRARY_PATH` and
no reachable volume it warns and shows the path as-is (dry-run only); a
real run fails fast with the volumes it tried.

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

### At scale against B2 (#44 execution, once credentials land)

Sequence, in order (each step's output goes in the dated drill record):
1. Install pinned restic (above); `restic version` = 0.20.0.
2. Dry-run plan: `DRY_RUN=1 bash scripts/backup.sh` — confirm the log shows
   the DB source (`COMPOSE_FILE=infra/compose.yaml`) and the resolved
   library host path + volume.
3. First real backup (systemd manual run or `bash scripts/backup.sh` with
   the VPS `.env` exported): pg_dump-first, sidecars kept, retention
   applied. Verify: `restic snapshots` lists it and
   `restic ls latest` shows the `pg.dump`.
4. Test-unlock with the password-manager copy (checklist step 4).
5. `MODE=dump` drill against B2 (gating): PASS = `drill-result.json`
   `pass:true` (meta count = DB count, sample SHA verifies) **plus** a
   SHA sweep over the 1,000-item sample: for the first 1,000 `meta.json`
   (sorted) under the restored library's `items/`, every stored
   `original.*` SHA-256 must equal its sidecar — 1,000/1,000. Record raw
   phase timings and restored bytes
   (`restic restore` size / `du -sh` of the restored library).
6. `MODE=rebuild` drill against B2 (recorded, not gating).
7. Extrapolation (never a claim at seed scale): measured restore
   throughput = restored bytes ÷ `restored_files` phase seconds (MB/s);
   extrapolated full-restore at budgeted fill (~88 GB usable) =
   88 GB ÷ MB/s. #44 gate: extrapolated ≤ 60 min (2× margin under the 2 h
   RTO). Write the math + both modes' timings into the dated record; the
   gate below lifts only on a recorded dump-mode PASS.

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
B2 at real corpus size is the unknown). Seed-scale timings **extrapolate
nothing** about B2 throughput at corpus size; they only prove the mechanics.

## PREP re-verification 2026-12-13 (#44, code/runbook only)

Checks actually re-run while landing the #44 prep fixes (no B2 contact, no
restic install, no heavy drill — host load budget owned by a parallel
ticket):

- `bash -n` on every `scripts/*.sh`: PASS.
- `DRY_RUN=1 bash scripts/backup.sh` plan logic: PASS — host `LIBRARY_PATH`
  used as-is; container path `/var/lib/nagame/library` resolved via a stub
  `docker volume inspect` to the volume mountpoint (logged with the volume
  name), subpath suffix preserved; `DB_CONTAINER` and `COMPOSE_FILE` (plus
  the `infra/compose.yaml` default) each logged as the DB source; dry-run
  created no workdir. Real run with an unresolvable container path fails
  fast naming the volumes tried.
- Tiny-seed file-repo backup + drill re-run: **deferred, not claimed** —
  no `restic` binary on this dev host (installing the pinned binary is a
  VPS step above), and a scratch-Postgres drill is not seconds-cheap
  under the parallel load budget. The 2026-12-12 local record above is
  the last actual backup/restore proof; rerun it in step 3–6 of the
  at-scale sequence once credentials land.

## Gate: no real imports before the drill passes

- [x] Mechanics proven locally: snapshot restorable end-to-end (files →
      dump-or-rebuild → Alembic head → verified counts/hashes), 2026-12-12.
- [x] #44 PREP landed 2026-12-13: systemd unit carries `WorkingDirectory`
      + `Environment=COMPOSE_FILE=infra/compose.yaml`; `backup.sh` resolves
      the host library mountpoint via `docker volume inspect` (logged) when
      `LIBRARY_PATH` is the container path or missing on host; restic pin
      (0.20.0) + checksum procedure and the owner credential checklist
      finalized above.
- [ ] **Still owed: the B2 backup + timed restore drill at scale.**
      BLOCKED on the owner checklist (account confirm → private bucket +
      region endpoint → bucket-scoped app key → restic password file 600
      + manager copy + test-unlock → values into VPS `.env`). No real B2
      backup has run. Do not fake it with the local repo, and do not lift
      this gate on seed-scale or extrapolated numbers.
- [ ] Dated B2 drill record filed here: both modes' raw phase timings,
      restored bytes/MB/s, the 1,000-item SHA sweep result, and the
      extrapolation math (dump-mode extrapolated ≤ 60 min at ~88 GB
      budgeted fill = 2× margin under the 2 h RTO).

**No real files are imported until the dump-mode B2 drill PASS is recorded
here.** The real-import checklist must reference the passing offsite drill
record by date.
