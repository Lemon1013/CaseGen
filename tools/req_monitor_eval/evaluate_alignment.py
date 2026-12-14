"""Offline benchmark evaluator for Requirement Monitor Jira-to-Section alignment."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any


def evaluate_predictions(dataset: list[dict[str, Any]]) -> dict[str, float]:
    """Compute micro/macro recall, precision, and F1 over labeled section lineage sets."""
    tp = fp = fn = 0
    for sample in dataset:
        gold = {str(x) for x in sample.get("expected_lineages", []) if x}
        pred = {str(x) for x in sample.get("predicted_lineages", []) if x}
        tp += len(gold & pred)
        fp += len(pred - gold)
        fn += len(gold - pred)
    precision = tp / (tp + fp) if (tp + fp) > 0 else 0.0
    recall = tp / (tp + fn) if (tp + fn) > 0 else 0.0
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) > 0 else 0.0
    return {
        "samples": float(len(dataset)),
        "tp": float(tp),
        "fp": float(fp),
        "fn": float(fn),
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "f1": round(f1, 4),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Evaluate Jira-to-section alignment accuracy.")
    parser.add_argument("--input", required=True, type=Path, help="Path to benchmark JSON array.")
    args = parser.parse_args()
    data = json.loads(args.input.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise SystemExit("Benchmark JSON must be a list of sample objects.")
    metrics = evaluate_predictions(data)
    print(json.dumps(metrics, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
