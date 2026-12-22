"""Evaluate decoded synthetic video. Ground truth is never passed to inference."""

import csv
import json
import platform
from collections import Counter
from itertools import groupby
from math import ceil
from time import perf_counter

from motionpaw.core import ROOT, Frame, settings
from motionpaw.media import SHA256, Landmarker, frame_data, open_source
from motionpaw.vision import Keypoints
from tools.studio import write

DEST = ROOT / "reports" / "M1"
LABELS = ["NEUTRAL", "FORWARD", "LEFT", "RIGHT", "STOP", "UNKNOWN", "INVALID"]


def target(i):
    # Index 0 is the first frame. Three transition frames before each held pose.
    for start, end, name in [
        (58, 74, "FORWARD"),
        (108, 124, "LEFT"),
        (158, 174, "RIGHT"),
        (201, 215, "STOP"),
    ]:
        if start <= i < start + 3 or end <= i < end + 3:
            return "UNKNOWN"
        if start + 3 <= i < end:
            return name
    return "NEUTRAL"


def main():
    DEST.mkdir(exist_ok=True)
    cap = open_source(ROOT / "samples" / "benchmark.avi")
    key = Keypoints(settings()["vision"])
    rows = []
    frames = []
    start = perf_counter()
    with Landmarker() as model:
        load = round((perf_counter() - start) * 1000, 2)
        for i in range(239):
            ok, image = cap.read()
            if not ok:
                raise RuntimeError(i)
            frames.append(image)
            tick = round(i * 1000 / 12)
            start = perf_counter()
            points = model.infer(image, tick)
            dt = round((perf_counter() - start) * 1000, 2)
            data = frame_data(image, points, i + 1, tick, tick)
            p = key.infer(Frame(**data), tick)
            rows.append(
                {
                    "index": i,
                    "ms": tick,
                    "expected": target(i),
                    "predicted": p.gesture,
                    "error": p.error,
                    "inference_ms": dt,
                    "points": json.dumps(points),
                }
            )
    cap.release()
    with (DEST / "predictions.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)
    matrix = Counter((r["expected"], r["predicted"]) for r in rows)
    with (DEST / "matrix.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["expected/predicted", *LABELS])
        for label in LABELS[:-1]:
            counts = [matrix[(label, p)] for p in LABELS]
            writer.writerow([label, *counts])
            print(label, counts)
    errors = [r["index"] for r in rows if r["expected"] != r["predicted"]]
    if errors:
        index = next(
            (i for i in errors if rows[i]["predicted"] in ("LEFT", "RIGHT", "FORWARD")), errors[0]
        )
        print("sample", rows[index])
        write(DEST / "mismatch.avi", frames[max(0, index - 6) : index + 7])
    durations = sorted(r["inference_ms"] for r in rows)
    summary = {
        "model_sha256": SHA256,
        "python": platform.python_version(),
        "source": "synthetic video",
        "frames": len(rows),
        "load_ms": load,
        "first_ten_ms": [r["inference_ms"] for r in rows[:10]],
        "p95_ms": durations[ceil(len(rows) * 0.95) - 1],
        "maximum_ms": max(durations),
        "over_300_ms": sum(d >= 300 for d in durations),
        "error_indices": errors,
        "sample_center": index if errors else None,
    }
    (DEST / "metrics.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(summary)
    print([(k, len(list(g))) for k, g in groupby(rows, key=lambda r: r["predicted"])])


if __name__ == "__main__":
    main()
