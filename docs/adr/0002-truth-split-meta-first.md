# 0002: Truth split and meta-first write order

Per-Item files plus `meta.json` (and `library.json` for taxonomy) are authoritative, Postgres is an expendable search projection rebuilt by `rebuild-index`, and writes commit `meta.json` first (tmp + fsync + rename under lock) with the projection second plus a verify/repair pass for crash windows. AI sidecars are written before their DB rows and are kept as truth, never recomputed by a rebuild.

Considered and rejected: Kist's DB-first write order (a crash between DB commit and sidecar write can leave the projection claiming files that do not exist) and Postgres-as-truth storage (a DB loss would be unrecoverable without a dump, defeating the files-only rebuild promise).
