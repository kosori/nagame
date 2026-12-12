# 0004: Inbox/CLI bulk-primary ingest

Bulk import is server-inbox + CLI primary (rsync/scp into the VPS inbox, dry-run plan, idempotent re-run for resumability across a 10k-file import), with web upload secondary (single file, progress, non-resumable in v1). This keeps the recovery path for a failed bulk import a matter of running the same command again, not re-uploading over HTTP.

Considered and rejected: resumable web upload as the bulk path (adds chunk/session machinery to the least reliable link) and watch-folder-only ingest without a dry-run plan (violates the lossless-import promise: every file accounted before anything is written).
