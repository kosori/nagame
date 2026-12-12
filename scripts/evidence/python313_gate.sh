#!/usr/bin/env bash
# Python 3.13 conditional gate for rapidocr-onnxruntime==1.4.4 (Phase-0).
#
# Tries, under a uv-managed 3.13 venv on this ARM64 host:
#   1. normal install  (uv pip install rapidocr-onnxruntime==1.4.4)
#   2. OCR smoke on one sample (must actually read text)
#   3. project resolution: a throwaway project with
#      requires-python >=3.13,<3.14 must `uv lock` + `uv sync` the pin
#      (this is what flipping the repo pins actually requires)
#   4. forced install (--ignore-requires-python) — evidence only, runs
#      only if step 1 failed; never sufficient to flip on its own.
# PyPI metadata for 1.4.4 declares requires_python <3.13. Empirically
# (uv 0.13.14) both the pip-style install and project resolution tolerate
# it on 3.13.18/aarch64 and the OCR smoke reads text — that is the pass.
# Output: key=value lines + a final GATE_VERDICT line.
set -uo pipefail

CACHE="${NAGAME_EVIDENCE_CACHE:-$HOME/nagame-evidence-cache}"
# Real uv binary (the mise shim loses its pinned-version context once we
# cd into the cache dir, which has no mise.toml). Run from the repo root.
UV_BIN="$(mise which uv 2>/dev/null || command -v uv)"
SAMPLES="${1:?usage: python313_gate.sh <ocr-samples-dir>}"
VENV="$CACHE/venv313"

rm -rf "$VENV"
uv venv --python 3.13 "$VENV" || { echo "GATE_VERDICT=FAIL venv-create"; exit 0; }
PY="$VENV/bin/python"
echo "python=$("$PY" -c 'import sys,platform; print(sys.version.split()[0], platform.machine())')"

echo "--- normal install ---"
uv pip install --python "$PY" "rapidocr-onnxruntime==1.4.4" 2>&1 | tail -6
NORMAL_OK=${PIPESTATUS[0]:-1}
# PIPESTATUS under `set -o pipefail`+tail: re-derive by import probe.
if "$PY" -c "import rapidocr_onnxruntime" 2>/dev/null; then NORMAL_OK=0; else NORMAL_OK=1; fi
echo "normal_install_ok=$NORMAL_OK"

smoke() {
  "$PY" - "$SAMPLES" <<'EOF'
import sys
from pathlib import Path
from rapidocr_onnxruntime import RapidOCR
engine = RapidOCR(det_use_cuda=False, cls_use_cuda=False, rec_use_cuda=False, use_angle_cls=False)
result, _ = engine(str(sorted(Path(sys.argv[1]).glob("*.png"))[0]))
texts = [r[1] for r in result] if result else []
print("SMOKE_BOXES=", len(texts))
for t in texts[:5]:
    print("SMOKE_TEXT=", t)
sys.exit(0 if texts else 4)
EOF
}

if [ "$NORMAL_OK" = 0 ]; then
  smoke; SMOKE_OK=$?
  echo "smoke_ok=$SMOKE_OK"
  [ "$SMOKE_OK" = 0 ] || { echo "GATE_VERDICT=FAIL smoke"; exit 0; }

  echo "--- project resolution (uv lock + uv sync, requires-python >=3.13,<3.14) ---"
  PROJ="$CACHE/proj313test"
  rm -rf "$PROJ"; mkdir -p "$PROJ/src/proj313test"
  cat > "$PROJ/pyproject.toml" <<'EOF'
[project]
name = "proj313test"
version = "0.0.0"
requires-python = ">=3.13,<3.14"
dependencies = ["rapidocr-onnxruntime==1.4.4"]
[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"
[tool.hatch.build.targets.wheel]
packages = ["src/proj313test"]
EOF
  touch "$PROJ/src/proj313test/__init__.py"
  if (cd "$PROJ" && "$UV_BIN" lock >/dev/null 2>&1 && "$UV_BIN" sync >/dev/null 2>&1); then
    echo "project_resolution_ok=1"
    echo "GATE_VERDICT=PASS-3.13"
  else
    echo "project_resolution_ok=0"
    echo "GATE_VERDICT=FAIL keep-3.12 (project uv lock/sync refused)"
  fi
  exit 0
fi

echo "--- forced install (--ignore-requires-python, evidence only) ---"
uv pip install --python "$PY" --ignore-requires-python "rapidocr-onnxruntime==1.4.4" 2>&1 | tail -6
if "$PY" -c "import rapidocr_onnxruntime" 2>/dev/null; then
  echo "forced_import_ok=1"
  smoke; echo "forced_smoke_exit=$?"
else
  echo "forced_import_ok=0"
fi
echo "GATE_VERDICT=FAIL keep-3.12 (normal install failed)"
