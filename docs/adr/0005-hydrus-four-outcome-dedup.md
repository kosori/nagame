# 0005: Hydrus four-outcome dedup model

Near-duplicate review adopts Hydrus's four outcomes — better-delete-other, keep-both-as-Alternates, not-related (remembered), and king-group with explicit cover — over a locked two-up compare, with decisions reversible. Exact SHA-256 duplicates never reach review: they append SourceProvenance at ingest.

Considered and rejected: a binary "delete duplicate?" prompt (destroys the keep-both and not-related cases that dominate real reference corpora) and automatic near-duplicate deletion (irreversible, and precision at the ambiguous tier is not good enough to act on without a human).
