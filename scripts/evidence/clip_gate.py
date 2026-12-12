#!/usr/bin/env python3
"""CLIP FP32 + INT8 evidence gate (Phase-0, ARM64).

Pinned model (ONNX export of laion OpenCLIP ViT-B/32, laion2B-s34B-b79K):
  repo:  onnx-community/CLIP-ViT-B-32-laion2B-s34B-b79K-ONNX
  rev:   de693d0c5a5b263ae94ece9bf751e0cda14305d8
  file:  onnx/model.onnx (merged vision+text, FP32)
The caller downloads it into the cache; this script sha256-verifies it
(--expect-sha256), then measures on generated samples:
  FP32: finite embeddings, per-dim variance > 0, deterministic repeat
        cosine, per-image latency (+ extrapolated 10k backfill ETA),
        text<->image sanity (each caption's top-1 should be its image).
  INT8: dynamic quantization (onnxruntime quantize_dynamic, QInt8) of the
        merged graph; measurement uses FP32 text embeddings as queries and
        compares INT8 vs FP32 image-embedding top-10 overlap per query.
        (Whole-graph quantize also touches text weights, but the INT8 text
        tower is never run here, so the measured quantity is the image
        tower's INT8 error exactly as a vision-only deployment would see.)
  Golden cosine: if --golden-ref <npy> (embeddings from an independent
        torch/OpenCLIP reference run on the same samples) is given, the
        min/mean cosine vs FP32 ONNX embeddings is reported.
"""

import argparse
import hashlib
import json
import os
import platform
import time
from pathlib import Path

import numpy as np
from PIL import Image

MODEL_REPO = "onnx-community/CLIP-ViT-B-32-laion2B-s34B-b79K-ONNX"
MODEL_REV = "de693d0c5a5b263ae94ece9bf751e0cda14305d8"
MEAN = np.array([0.48145466, 0.4578275, 0.40821073], dtype=np.float32)
STD = np.array([0.26862954, 0.26130258, 0.27577711], dtype=np.float32)


def sha256_file(path: Path) -> str:
    """Return the sha256 hex digest of a file."""
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def preprocess(path: Path) -> np.ndarray:
    """CLIP preprocess: resize shortest side to 224, center crop, normalize."""
    img = Image.open(path).convert("RGB")
    w, h = img.size
    scale = 224 / min(w, h)
    resized = img.resize((round(w * scale), round(h * scale)), Image.BICUBIC)
    left = (resized.width - 224) // 2
    top = (resized.height - 224) // 2
    crop = resized.crop((left, top, left + 224, top + 224))
    arr = np.asarray(crop, dtype=np.float32) / 255.0
    arr = (arr - MEAN) / STD
    return arr.transpose(2, 0, 1)[None].astype(np.float32)


def normalize(emb: np.ndarray) -> np.ndarray:
    """L2-normalize rows of an embedding matrix."""
    return emb / np.linalg.norm(emb, axis=1, keepdims=True)


def percentiles(values: list[float]) -> dict:
    """Return mean/p50/p95/max of a latency list (seconds)."""
    arr = np.asarray(values, dtype=float)
    return {
        "mean_s": float(arr.mean()),
        "p50_s": float(np.percentile(arr, 50)),
        "p95_s": float(np.percentile(arr, 95)),
        "max_s": float(arr.max()),
        "n": int(len(values)),
    }


def topk_overlap(fp32_top: list[list[int]], int8_top: list[list[int]], k: int = 10) -> dict:
    """Per-query |top-k(fp32) intersect top-k(int8)| / k, plus aggregates."""
    overlaps = [
        len(set(a[:k]) & set(b[:k])) / k for a, b in zip(fp32_top, int8_top, strict=True)
    ]
    return {
        "mean_overlap": float(np.mean(overlaps)),
        "min_overlap": float(np.min(overlaps)),
        "per_query": [round(float(o), 3) for o in overlaps],
    }


def main() -> None:
    """Run the CLIP gate and write a JSON report to --out."""
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True)
    ap.add_argument("--tokenizer", required=True)
    ap.add_argument("--expect-sha256", default="")
    ap.add_argument("--samples", required=True, help="dir with clip images + captions.json")
    ap.add_argument("--out", required=True)
    ap.add_argument("--vision-model", default="",
                    help="optional vision-only ONNX (extract_vision.py output); "
                         "latency + INT8 measured on it instead of the merged graph")
    ap.add_argument("--golden-ref", default="", help="optional .npy reference image embeddings")
    ap.add_argument("--int8-model", default="", help="path to write dynamically quantized model")
    ap.add_argument("--skip-int8", action="store_true")
    args = ap.parse_args()

    import onnxruntime as ort
    from tokenizers import Tokenizer

    model_path = Path(args.model)
    digest = sha256_file(model_path)
    result: dict = {
        "model_repo": MODEL_REPO,
        "model_rev": MODEL_REV,
        "model_path": str(model_path),
        "model_bytes": model_path.stat().st_size,
        "model_sha256": digest,
        "onnxruntime": ort.__version__,
        "platform": platform.machine(),
        "python": platform.python_version(),
    }
    if args.expect_sha256 and args.expect_sha256 != digest:
        result["sha256_mismatch"] = {"expected": args.expect_sha256, "actual": digest}

    samples_dir = Path(args.samples)
    captions: dict = json.loads((samples_dir / "captions.json").read_text())
    names = sorted(captions)
    inputs = np.concatenate([preprocess(samples_dir / n) for n in names])

    tokenizer = Tokenizer.from_file(args.tokenizer)
    token_rows = []
    attn_rows = []
    for name in names:
        enc = tokenizer.encode(captions[name])
        ids = list(enc.ids)[:77]
        token_rows.append(ids + [0] * (77 - len(ids)))
        attn_rows.append([1] * len(ids) + [0] * (77 - len(ids)))
    token_ids = np.asarray(token_rows, dtype=np.int64)
    attn_mask = np.asarray(attn_rows, dtype=np.int64)

    sess_opts = ort.SessionOptions()
    sess_opts.intra_op_num_threads = 2
    sess = ort.InferenceSession(str(model_path), sess_opts, providers=["CPUExecutionProvider"])
    in_names = [i.name for i in sess.get_inputs()]
    out_names = [o.name for o in sess.get_outputs()]
    result["inputs"] = in_names
    result["outputs"] = out_names
    img_in = "pixel_values" if "pixel_values" in in_names else in_names[0]
    txt_in = "input_ids" if "input_ids" in in_names else in_names[-1]
    img_out = "image_embeds" if "image_embeds" in out_names else out_names[0]

    def full_feed(session: ort.InferenceSession, pixels: np.ndarray,
                  tokens: np.ndarray, attn: np.ndarray) -> dict:
        """Build a feed dict covering every required input of the session."""
        available = {i.name for i in session.get_inputs()}
        feed = {}
        if img_in in available:
            feed[img_in] = pixels
        if txt_in in available:
            feed[txt_in] = tokens
        if "attention_mask" in available:
            feed["attention_mask"] = attn
        return feed

    def run_images(session: ort.InferenceSession, pixel_batch: np.ndarray) -> np.ndarray:
        """Run one image at a time (batch=1) and collect image embeddings."""
        embeds = []
        for row in pixel_batch:
            feed = full_feed(session, row[None], token_ids[:1], attn_mask[:1])
            embeds.append(session.run([img_out], feed)[0][0])
        return np.asarray(embeds)

    # Image measurement session: vision-only subgraph if provided, else merged.
    img_session = sess
    img_model_path = model_path
    if args.vision_model:
        img_model_path = Path(args.vision_model)
        img_session = ort.InferenceSession(
            str(img_model_path), sess_opts, providers=["CPUExecutionProvider"]
        )
        result["vision_model_path"] = str(img_model_path)
        result["vision_model_bytes"] = img_model_path.stat().st_size
        result["vision_model_sha256"] = sha256_file(img_model_path)
        result["loadavg_at_start"] = [round(float(x), 2) for x in os.getloadavg()]

    # Warmup (excluded from latency).
    _ = run_images(img_session, inputs[:3])

    latencies: list[float] = []
    fp32_embeds = []
    for row in inputs:
        t0 = time.perf_counter()
        feed = full_feed(img_session, row[None], token_ids[:1], attn_mask[:1])
        fp32_embeds.append(img_session.run([img_out], feed)[0][0])
        latencies.append(time.perf_counter() - t0)
    fp32_embeds = np.asarray(fp32_embeds)

    if args.vision_model:
        # Equivalence: vision-only embeds must match merged-graph embeds.
        merged_embeds = np.asarray(
            sess.run([img_out], full_feed(sess, inputs, token_ids, attn_mask))[0]
        )
        equiv_cos = np.sum(
            normalize(fp32_embeds.astype(np.float64))
            * normalize(merged_embeds.astype(np.float64)),
            axis=1,
        )
        result["vision_extraction_cosine_min"] = float(np.min(equiv_cos))
        result["vision_extraction_cosine_mean"] = float(np.mean(equiv_cos))

    # Merged graph requires both inputs; image tower output is discarded.
    feed_text = full_feed(
        sess, np.repeat(inputs[:1], len(names), axis=0), token_ids, attn_mask
    )
    text_out = "text_embeds" if "text_embeds" in out_names else out_names[-1]
    fp32_text = normalize(np.asarray(sess.run([text_out], feed_text)[0], dtype=np.float64))
    fp32_img_n = normalize(fp32_embeds.astype(np.float64))

    sims = fp32_text @ fp32_img_n.T
    top1_self = int(np.sum(np.argmax(sims, axis=1) == np.arange(len(names))))
    caption_of = [captions[n] for n in names]
    group_top1 = int(
        np.sum([caption_of[int(np.argmax(row))] == caption_of[i]
                for i, row in enumerate(sims)])
    )

    # Determinism: rerun first 8 images, cosine vs first run.
    rerun = run_images(img_session, inputs[:8])
    det_cos = np.sum(normalize(rerun.astype(np.float64)) * fp32_img_n[:8], axis=1)
    result["loadavg_at_end"] = [round(float(x), 2) for x in os.getloadavg()]

    result["fp32"] = {
        "finite": bool(np.all(np.isfinite(fp32_embeds))),
        "shape": list(fp32_embeds.shape),
        "per_dim_var_mean": float(np.mean(np.var(fp32_embeds, axis=0))),
        "per_dim_var_min": float(np.min(np.var(fp32_embeds, axis=0))),
        "deterministic_repeat_cosine_min": float(np.min(det_cos)),
        "deterministic_repeat_cosine_mean": float(np.mean(det_cos)),
        "caption_top1_self_match": f"{top1_self}/{len(names)}",
        "caption_group_top1_match": f"{group_top1}/{len(names)}",
        "latency_s": percentiles(latencies),
        "backfill_10k_eta_hours_at_mean": float(np.mean(latencies) * 10_000 / 3600),
        "backfill_10k_eta_hours_at_p95": float(np.percentile(latencies, 95) * 10_000 / 3600),
    }

    if args.golden_ref:
        ref = np.load(args.golden_ref)
        golden_cos = np.sum(fp32_img_n[: len(ref)] * normalize(ref.astype(np.float64)), axis=1)
        result["fp32"]["golden_cosine_min"] = float(np.min(golden_cos))
        result["fp32"]["golden_cosine_mean"] = float(np.mean(golden_cos))

    if not args.skip_int8:
        from onnxruntime.quantization import QuantType, quantize_dynamic

        int8_path = Path(args.int8_model) if args.int8_model else model_path.with_suffix(".int8.onnx")
        t0 = time.perf_counter()
        quantize_dynamic(str(img_model_path), str(int8_path), weight_type=QuantType.QInt8)
        quantize_s = time.perf_counter() - t0

        sess8 = ort.InferenceSession(str(int8_path), sess_opts, providers=["CPUExecutionProvider"])
        lat8: list[float] = []
        int8_embeds = []
        for row in inputs:
            t = time.perf_counter()
            feed = full_feed(sess8, row[None], token_ids[:1], attn_mask[:1])
            int8_embeds.append(sess8.run([img_out], feed)[0][0])
            lat8.append(time.perf_counter() - t)
        int8_embeds = np.asarray(int8_embeds)
        int8_img_n = normalize(int8_embeds.astype(np.float64))

        def topk(matrix: np.ndarray, k: int = 10) -> list[list[int]]:
            """Argsort rows descending, take top-k indexes."""
            return [list(row) for row in np.argsort(-matrix, axis=1)[:, :k]]

        fp32_sims = fp32_text @ fp32_img_n.T
        int8_sims = fp32_text @ int8_img_n.T
        overlap = topk_overlap(topk(fp32_sims), topk(int8_sims), k=10)
        img_cosine = np.sum(fp32_img_n * int8_img_n, axis=1)
        result["int8"] = {
            "quantize_dynamic_s": quantize_s,
            "model_bytes": int8_path.stat().st_size,
            "model_sha256": sha256_file(int8_path),
            "finite": bool(np.all(np.isfinite(int8_embeds))),
            "fp32_vs_int8_cosine_mean": float(np.mean(img_cosine)),
            "fp32_vs_int8_cosine_min": float(np.min(img_cosine)),
            "top10_overlap": overlap,
            "gate_pass_mean_overlap_ge_0.90": bool(overlap["mean_overlap"] >= 0.90),
            "latency_s": percentiles(lat8),
        }

    out_path = Path(args.out)
    out_path.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
