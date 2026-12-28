#!/usr/bin/env python3
"""Make a copy of the voice model that also reports how long each sound lasts.

The model already calculates this internally. This only exposes it as a second
output, so the audio stays the same. Needed for word-by-word captions.
"""
import argparse
from pathlib import Path

import onnx
from onnx import TensorProto, helper


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("target", type=Path)
    args = parser.parse_args()

    model = onnx.load(args.source)
    producer = {out: node for node in model.graph.node for out in node.output}
    found = []
    # The durations are computed as round -> at least 1 -> whole number.
    for node in model.graph.node:
        if node.op_type != "Cast":
            continue
        clip = producer.get(node.input[0])
        if clip is None or clip.op_type != "Clip":
            continue
        rounded = producer.get(clip.input[0])
        if rounded is not None and rounded.op_type == "Round":
            found.append(node.output[0])
    if len(found) != 1:
        raise SystemExit(f"Expected one duration value in the model, found {len(found)}.")

    model.graph.node.append(helper.make_node("Identity", [found[0]], ["duration"]))
    model.graph.output.append(helper.make_tensor_value_info("duration", TensorProto.INT64, None))
    onnx.save(model, args.target)
    print(f"wrote {args.target}")


if __name__ == "__main__":
    main()
