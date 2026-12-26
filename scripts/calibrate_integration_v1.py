"""Exercise threshold selection on labelled public pairs. No model or network calls."""

import argparse
import json
from pathlib import Path

from backend.services.integration_protocol import sha
from backend.services.integration_search import MANIFEST, score


def calibrate(rows):
    for step in range(101):
        threshold = step / 100
        shown = [row for row in rows if score(row["query"], row["candidate"]) >= threshold]
        hits = sum(bool(row["relevant"]) for row in shown)
        if shown and hits / len(shown) >= 0.95 and not any(row["cross_subject"] for row in shown):
            return {
                "threshold": threshold,
                "total": len(rows),
                "returned": len(shown),
                "hits": hits,
                "false_positive": len(shown) - hits,
                "precision": hits / len(shown),
                "coverage": len(shown) / len(rows),
                "zero_result": 1 - len(shown) / len(rows),
            }
    return {"threshold": None, "total": len(rows)}


def synthetic(cut):
    return [
        dict(query=[1.0, 0.0], candidate=[s, (1 - s * s) ** 0.5], relevant=s >= cut, cross_subject=s < 0.5)
        for s in (cut - 0.001, cut, cut + 0.001, 0.0, 0.3, 1.0)
    ]


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--pairs", type=Path, help="Local JSON grouped by questions and animations")
    args = parser.parse_args()
    pairs = (
        json.loads(args.pairs.read_text())
        if args.pairs
        else dict(questions=synthetic(0.85), animations=synthetic(0.82))
    )
    print(
        json.dumps(
            {
                "synthetic": not args.pairs,
                "manifest": sha(MANIFEST),
                "production_calibrated": False,
                "sides": {k: calibrate(rows) for k, rows in pairs.items()},
            },
            indent=2,
        )
    )
