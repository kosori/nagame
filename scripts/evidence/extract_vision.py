#!/usr/bin/env python3
"""Extract the vision-only subgraph from the merged CLIP ONNX graph.

The pinned laion OpenCLIP ONNX is a merged vision+text graph requiring
pixel_values + input_ids + attention_mask on every run. For image-only
latency/INT8 measurement we prune the graph to the nodes reachable
backwards from image_embeds (onnx.compose.extract_model was removed in
onnx 1.23, so this is a small explicit prune: keep reachable nodes,
initializers, and the pixel_values input). The caller verifies
equivalence (cosine vs merged image_embeds) before trusting it.
"""

import argparse
from pathlib import Path


def main() -> None:
    """Prune merged model to pixel_values -> image_embeds, write to --out."""
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    import onnx
    from onnx import helper

    model = onnx.load(args.model)
    graph = model.graph
    keep_inputs = {"pixel_values"}
    needed = {"image_embeds"}
    kept_nodes = []
    # Backward reachability: repeatedly walk nodes in reverse, keeping a
    # node if any of its outputs is needed, then mark its inputs needed.
    for _ in range(len(graph.node) + 1):
        progress = False
        for node in reversed(graph.node):
            if node in kept_nodes:
                continue
            if any(out in needed for out in node.output):
                kept_nodes.append(node)
                needed.update(i for i in node.input if i)
                progress = True
        if not progress:
            break
    kept_nodes.reverse()

    initializer_names = {t.name for t in graph.initializer}
    used_initializers = [t for t in graph.initializer if t.name in needed]
    value_info = {v.name: v for v in list(graph.value_info) + list(graph.output)}
    inputs = [v for v in graph.input if v.name in keep_inputs]
    outputs = [value_info["image_embeds"]]

    new_graph = helper.make_graph(
        kept_nodes,
        "vision_only",
        inputs,
        outputs,
        initializer=used_initializers,
    )
    new_model = onnx.ModelProto()
    new_model.CopyFrom(model)
    new_model.graph.CopyFrom(new_graph)
    onnx.checker.check_model(new_model)

    out = Path(args.out)
    onnx.save_model(new_model, str(out))
    print(f"nodes_before={len(graph.node)} nodes_after={len(kept_nodes)}")
    print(f"initializers_before={len(initializer_names)} after={len(used_initializers)}")
    print(f"wrote {out} ({out.stat().st_size:,} bytes)")


if __name__ == "__main__":
    main()
