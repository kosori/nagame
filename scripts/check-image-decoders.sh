#!/usr/bin/env bash
# Decoder asserts for the built API image (#29). Not skippable: any missing
# decoder or failed decode exits nonzero.
#   1. ffmpeg ships a libjxl (JPEG XL) decoder.
#   2. ffmpeg extracts a still from a tiny embedded JXL fixture (the same
#      64x48 codestream as tests/test_preview.py) at full size.
#   3. pillow-heif encodes + reopens HEIC and AVIF stills.
# Usage: bash scripts/check-image-decoders.sh [image]   (default nagame-api:ci)
set -euo pipefail

IMAGE="${1:-nagame-api:ci}"

echo "==> ffmpeg jpegxl decoder present in $IMAGE"
docker run --rm --entrypoint sh "$IMAGE" -ec '
  ffmpeg -hide_banner -decoders 2>/dev/null | grep -w jpegxl
'

echo "==> ffmpeg JXL still extraction (64x48 fixture)"
docker run --rm --entrypoint sh "$IMAGE" -ec '
  python3 -c "import base64,pathlib; pathlib.Path(\"/tmp/tiny.jxl\").write_bytes(base64.b64decode(\"/wrLBgATiAIAEAG1nyAAABUqo4wbvJzr+fJDh8W0jesMbbVtYQljs70wSAiAC8kjL8Z41xBWAgODB\" \"E+Lo8jlAsIAEAXCHPY28iCA33glCQ==\"))"
  ffmpeg -v error -y -i /tmp/tiny.jxl -frames:v 1 /tmp/tiny.png
  python3 -c "from PIL import Image; img=Image.open(\"/tmp/tiny.png\"); assert img.size==(64,48), img.size; print(\"jxl still:\", img.size)"
'

echo "==> pillow-heif HEIC/AVIF encode+open smoke"
docker run --rm -i --entrypoint python3 "$IMAGE" - <<'PY'
from PIL import Image
import pillow_heif

pillow_heif.register_heif_opener()
img = Image.new("RGB", (64, 48), (220, 30, 30))
for name, fmt in (("/tmp/smoke.heic", "HEIF"), ("/tmp/smoke.avif", "AVIF")):
    img.save(name, format=fmt)
    with Image.open(name) as opened:
        opened.load()
        assert opened.size == (64, 48), (name, opened.size)
        print("decode ok:", name, opened.format, opened.size)
PY

echo "image decoder asserts passed for $IMAGE"
