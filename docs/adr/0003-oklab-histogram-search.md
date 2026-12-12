# 0003: OKLab histogram color search

Color search uses a sparse per-Item OKLab histogram (bins with mean Lab + weight, Abacus-style) scored against the filtered set, with palette swatches kept as an ingest-derived UI derivative only. Histograms search by color distribution rather than by nearest single swatch or pixel distance.

Considered and rejected: palette-8 swatches as the search key (too coarse: a small accent color never wins a swatch) and Lab/CIEDE2000 distance search as in Kist (perceptual Lab is fine for swatch UI, but OKLab histograms give smoother weighted scoring over sparse bins).
