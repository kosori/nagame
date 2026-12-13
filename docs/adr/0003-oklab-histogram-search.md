# 0003: OKLab histogram color search

Color search uses a sparse per-Item OKLab histogram (bins with mean Lab + weight, Abacus-style) scored against the filtered set, with palette swatches kept as an ingest-derived UI derivative only. Histograms search by color distribution rather than by nearest single swatch or pixel distance.

Considered and rejected: palette-8 swatches as the search key (too coarse: a small accent color never wins a swatch) and Lab/CIEDE2000 distance search as in Kist (perceptual Lab is fine for swatch UI, but OKLab histograms give smoother weighted scoring over sparse bins).

Addendum (#27): stored histograms now drop bins below 2% mass before the 512-bin cap (weights stay unnormalized), with one documented fallback guard: if that filter would empty the set — a noisy photo whose every bin is under 2% — the 8 heaviest bins are kept instead, so an Item never stores an empty histogram. The palette-8 UI derivative is derived from the surviving bins by deterministic weighted k-means (heaviest-seed + farthest-point init, ≤20 Lloyd iterations), never from pixels; a sidecar-only backfill recomputes filter + palette for pre-existing Items without re-running previews.
