# Phase-0 evidence gates (ticket #3)

Reproducible measurement harnesses for the conditional Phase-0 decisions.
Results land in `docs/evidence-phase0.md`; scripts write JSON to stdout/out
files so a rerun can be diffed against the recorded numbers.

Host assumptions: ARM64 VPS class (aarch64, 2 cores). All Python gates run
in a throwaway uv venv outside the repo (default `~/nagame-evidence-cache`):

```bash
export NAGAME_EVIDENCE_CACHE=~/nagame-evidence-cache
# Post-flip the repo is on 3.13; the recorded CLIP/OCR numbers were
# measured pre-flip on 3.12.16 — either works, recording the venv's
# Python version in the JSON output is what matters.
uv venv --python 3.13 $NAGAME_EVIDENCE_CACHE/venv313
uv pip install --python $NAGAME_EVIDENCE_CACHE/venv313/bin/python \
  numpy pillow onnx onnxruntime "rapidocr-onnxruntime==1.4.4" tokenizers
PY=$NAGAME_EVIDENCE_CACHE/venv313/bin/python
```

Golden-reference extras (optional, heavy): `torch --index-url
https://download.pytorch.org/whl/cpu` + `open_clip_torch` in the same
venv, then `torch_golden.py` against the laion checkpoint.

## Steps

```bash
# 1. Deterministic sample corpora (~50MP JPEG included)
$PY scripts/evidence/make_samples.py --out $NAGAME_EVIDENCE_CACHE/samples

# 2a. CLIP: download the pinned FP32 ONNX (rev + expected sha256 are in
#     docs/evidence-phase0.md), extract the vision subgraph, then:
$PY scripts/evidence/extract_vision.py \
  --model $NAGAME_EVIDENCE_CACHE/clip/model.onnx \
  --out $NAGAME_EVIDENCE_CACHE/clip/vision.onnx
$PY scripts/evidence/clip_gate.py \
  --model $NAGAME_EVIDENCE_CACHE/clip/model.onnx \
  --vision-model $NAGAME_EVIDENCE_CACHE/clip/vision.onnx \
  --tokenizer $NAGAME_EVIDENCE_CACHE/clip/tokenizer.json \
  --samples $NAGAME_EVIDENCE_CACHE/samples/clip \
  --int8-model $NAGAME_EVIDENCE_CACHE/clip/vision.int8.onnx \
  --out $NAGAME_EVIDENCE_CACHE/clip-result.json
# Golden cosine: $PY scripts/evidence/torch_golden.py --checkpoint <laion
# open_clip_pytorch_model.bin> --samples .../samples/clip --out golden-ref.npy
# then rerun clip_gate.py with --golden-ref golden-ref.npy

# 2b. RapidOCR EN throughput at intended (1024 long edge) + 1080p
$PY scripts/evidence/ocr_gate.py \
  --samples $NAGAME_EVIDENCE_CACHE/samples/ocr \
  --out $NAGAME_EVIDENCE_CACHE/ocr-result.json

# 3. Python 3.13 conditional (rapidocr-onnxruntime==1.4.4 under 3.13)
bash scripts/evidence/python313_gate.sh $NAGAME_EVIDENCE_CACHE/samples/ocr

# 4. pgvector 50k x halfvec(512): exact scan + HNSW build/query timing
docker run -d --name nagame-evidence-pg --shm-size=1gb \
  -e POSTGRES_PASSWORD=evidence -e POSTGRES_DB=nagame_evidence \
  -p 127.0.0.1:15432:5432 \
  pgvector/pgvector:0.8.7-pg17@sha256:b513c48566e4777cd3370451400000c78eda6a08131d68f4c31d4a76f27bd8fd
docker exec -i nagame-evidence-pg psql -U postgres -d nagame_evidence \
  -v ON_ERROR_STOP=1 < scripts/evidence/pgvector_gate.sql

# 5. Adversarial preview containment (uses the pg container from step 4;
#    the huge.pdf cases additionally need poppler's pdftoppm on PATH)
$PY scripts/evidence/preview_containment.py \
  --samples $NAGAME_EVIDENCE_CACHE/samples \
  --pg-container nagame-evidence-pg \
  --out $NAGAME_EVIDENCE_CACHE/containment-result.json
```

Notes:

- Bulk artifacts (models, samples, venvs) live in the evidence cache,
  never in the repo. Only scripts + the results doc are committed.
- `clip_gate.py --skip-int8` skips dynamic quantization; `--golden-ref`
  accepts a `.npy` of reference image embeddings from an independent
  torch/OpenCLIP run for the golden-cosine check.
- `pgvector_gate.sql` is seeded (`setseed(0.42)`) so the synthetic corpus
  is identical across reruns.
