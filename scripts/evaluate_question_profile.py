"""Score synthetic JSONL using the frozen rules, without persistence or model calls."""
import argparse
from collections import Counter, defaultdict
from datetime import timedelta
import json
from math import sqrt
from pathlib import Path

from backend.services.question_profile_rules import (
    EXTRACTOR_VERSION, RULEBOOK_VERSION, UNKNOWN, Context, Label, classify, current_turn_action,
)

CRITICAL = {"request_goal", "provenance", "uptake"}
ATTRIBUTIONS = {
    "provenance": {"self_explicit"},
    "uptake": {"apply", "extend_or_correct"},
    "request_goal": {"hint_to_continue", "check_attempt", "answer_requested", "explain_concept"},
}


def interval(success, total):
    if not total:
        return None
    proportion = success / total
    half = 1.96 * sqrt(proportion * (1 - proportion) / total + 1.96**2 / (4 * total**2))
    center = proportion + 1.96**2 / (2 * total)
    denominator = 1 + 1.96**2 / total
    return [max(0, (center - half) / denominator), min(1, (center + half) / denominator)]


def rate(success, total):
    return {"n": total, "success": success, "rate": success / total if total else None, "ci95": interval(success, total)}


def f1(tp, fp, fn):
    denominator = 2 * tp + fp + fn
    return 2 * tp / denominator if denominator else None


def kappa(pairs, *, ordinal=None):
    if not pairs:
        return None
    left, right = (Counter(pair[column] for pair in pairs) for column in (0, 1))
    def disagreement(a, b):
        if ordinal:
            return ((ordinal.index(a) - ordinal.index(b)) / (len(ordinal) - 1)) ** 2
        return float(a != b)
    n = len(pairs)
    observed = sum(disagreement(a, b) for a, b in pairs) / n
    expected = sum(disagreement(a, b) * na * nb for a, na in left.items() for b, nb in right.items()) / n**2
    return 1 - observed / expected if expected else None


def evaluate(rows):
    counts = defaultdict(Counter)
    labels = defaultdict(Counter)
    pairs = defaultdict(list)
    reviewers = defaultdict(list)
    errors = []
    cases = set()
    for row in rows:
        case_id = row["id"]
        if case_id in cases:
            raise ValueError(f"duplicate case id: {case_id}")
        cases.add(case_id)
        contextual = dict(row.get("context", {}))
        if "elapsed_hours" in contextual:
            contextual["elapsed"] = timedelta(hours=contextual.pop("elapsed_hours"))
        result = classify(row["text"], row.get("visible_reply", ""), context=Context(row["subject"], **contextual))
        segments = result["segments"]
        strata = {"all", row["subject"], "short" if len(row["text"].strip()) <= 8 else "long",
                  "image" if contextual.get("has_image") else "text", *row.get("strata", [])}
        for stratum in strata:
            counts[stratum]["cases"] += 1
        for expected in row["expected"]:
            index = expected.get("segment", 0)
            prediction = segments[index] if index < len(segments) else {}
            for field, gold in expected.items():
                if field in {"segment", "span"}:
                    continue
                actual = prediction.get(field, [Label.UNCLEAR] if field == "labels" else UNKNOWN)
                if field == "labels":
                    actual, gold = set(actual) - {Label.UNCLEAR}, set(gold) - {Label.UNCLEAR}
                    for label in set(Label) - {Label.UNCLEAR}:
                        counts["all"]["label_agreements"] += (label in actual) == (label in gold)
                        counts["all"]["label_decisions"] += 1
                        if label in actual & gold:
                            labels[label]["tp"] += 1
                        elif label in actual:
                            labels[label]["fp"] += 1
                        elif label in gold:
                            labels[label]["fn"] += 1
                high = prediction.get("confidence_by_field", {}).get(field) == "high"
                known = bool(actual) and actual not in (UNKNOWN, "ambiguous", "not_assessed")
                gold_known = bool(gold) and gold not in (UNKNOWN, "ambiguous", "not_assessed")
                critical = field in CRITICAL
                over = critical and isinstance(actual, str) and actual in ATTRIBUTIONS[field] and actual != gold
                for stratum in strata | {f"field:{field}"}:
                    stat = counts[stratum]
                    stat["fields"] += 1
                    stat["high"] += high and known
                    stat["high_correct"] += high and known and actual == gold
                    stat["critical"] += critical
                    stat["over"] += over
                    stat["gold_unknown"] += not gold_known
                    stat["correct_abstain"] += not gold_known and not known
                if (high and actual != gold) or over:
                    errors.append({"id": case_id, "segment": index, "field": field})
        if row.get("pair_id"):
            pairs[row["pair_id"]].append([s["labels"] for s in segments])
        for field, pair in row.get("reviewers", {}).items():
            reviewers[field].append(tuple(pair))
        if row.get("expected_action"):
            counts["current_turn"]["actions"] += 1
            counts["current_turn"]["correct"] += current_turn_action(result) == row["expected_action"]
    by_label = {label: {"support": stats["tp"] + stats["fn"], "f1": f1(stats["tp"], stats["fp"], stats["fn"])}
                for label in sorted(set(Label) - {Label.UNCLEAR}) for stats in [labels[label]]}
    defined = [row["f1"] for row in by_label.values() if row["f1"] is not None]
    totals = sum(labels.values(), Counter())
    comparable = [pair for pair in pairs.values() if len(pair) == 2]
    action_counts = counts.pop("current_turn", Counter())
    return {
        "rulebook_version": RULEBOOK_VERSION,
        "extractor_version": EXTRACTOR_VERSION,
        "strata": {
            name: {"cases": stat["cases"], "high_precision": rate(stat["high_correct"], stat["high"]),
                   "high_coverage": rate(stat["high"], stat["fields"]),
                   "over_attribution": rate(stat["over"], stat["critical"]),
                   "correct_abstention": rate(stat["correct_abstain"], stat["gold_unknown"]),
                   "evidence_insufficient": stat["cases"] < 30}
            for name, stat in sorted(counts.items())
        },
        "labels": by_label,
        "micro_f1": f1(totals["tp"], totals["fp"], totals["fn"]),
        "macro_f1": sum(defined) / len(defined) if defined else None,
        "label_agreement": rate(counts["all"]["label_agreements"], counts["all"]["label_decisions"]),
        "short_long_pair_agreement": rate(sum(a == b for a, b in comparable), len(comparable)),
        "reviewer_kappa": {
            field: {"n": len(values), "kappa": kappa(values, ordinal=("ambiguous", "context_resolved", "explicit")
                    if field == "specificity" else None)}
            for field, values in reviewers.items()
        },
        "current_turn_action_agreement": rate(action_counts["correct"], action_counts["actions"]),
        "high_or_over_attribution_errors": errors,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("jsonl", type=Path)
    args = parser.parse_args()
    with args.jsonl.open(encoding="utf-8") as file:
        report = evaluate(json.loads(line) for line in file if line.strip())
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
