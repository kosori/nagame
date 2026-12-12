#!/usr/bin/env python3
"""Golden reference embeddings from torch OpenCLIP (independent of ONNX).

Loads the pinned laion OpenCLIP ViT-B-32 checkpoint (open_clip format,
laion2B-s34B-b79K) with open_clip_torch and embeds the CLIP sample set
using OpenCLIP's own preprocess. Output .npy feeds clip_gate.py
--golden-ref for the golden-image cosine check (>= 0.99 gate).

Optional/heavy deps (not in the light evidence venv):
  pip install torch --index-url https://download.pytorch.org/whl/cpu
  pip install open_clip_torch
Checkpoint: laion/CLIP-ViT-B-32-laion2B-s34B-b79K/open_clip_pytorch_model.bin
"""

import argparse
import json
from pathlib import Path

import numpy as np


def main() -> None:
    """Embed samples with torch OpenCLIP; save normalized embeddings .npy."""
    ap = argparse.ArgumentParser()
    ap.add_argument("--checkpoint", required=True)
    ap.add_argument("--samples", required=True, help="dir with clip images + captions.json")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    import open_clip
    import torch
    from PIL import Image

    model, _preprocess_train, preprocess = open_clip.create_model_and_transforms(
        "ViT-B-32", pretrained=args.checkpoint
    )
    model.eval()

    samples_dir = Path(args.samples)
    captions: dict = json.loads((samples_dir / "captions.json").read_text())
    names = sorted(captions)

    embeds = []
    with torch.no_grad():
        for name in names:
            img = Image.open(samples_dir / name).convert("RGB")
            tensor = preprocess(img).unsqueeze(0)
            emb = model.encode_image(tensor)
            embeds.append(emb.numpy()[0])
    arr = np.asarray(embeds, dtype=np.float64)
    arr = arr / np.linalg.norm(arr, axis=1, keepdims=True)
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    np.save(args.out, arr.astype(np.float32))
    print(f"wrote {args.out} shape={arr.shape}")


if __name__ == "__main__":
    main()
