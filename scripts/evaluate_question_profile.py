"""Score synthetic JSONL using the frozen rules, without persistence or model calls."""
import argparse
from collections import Counter, defaultdict
from datetime import timedelta
import json
from itertools import product
from math import sqrt
from pathlib import Path

from backend.services.question_profile_rules import (
    EXTRACTOR_VERSION, RULEBOOK_VERSION, UNKNOWN, Context, Label, classify, current_turn_action, prepare_context,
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


def _align(expected, segments):
    if any("span" not in gold for gold in expected):
        raise ValueError("span alignment requires gold spans")
    def overlap(gold, prediction):
        a, b = gold["span"], prediction["span"]
        return max(0, min(a[1], b[1]) - max(a[0], b[0]))

    choices = [[None, *(i for i, pred in enumerate(segments) if overlap(gold, pred))] for gold in expected]
    def keep(group):
        assigned = [i for i in group if i is not None]
        return len(assigned) == len(set(assigned))
    def score(group):
        return (
            sum(overlap(gold, segments[i]) for gold, i in zip(expected, group) if i is not None),
            sum(i is not None for i in group),
            tuple(-i if i is not None else -4 for i in group),
        )
    indices = max((group for group in product(*choices) if keep(group)), key=score)
    return [segments[i] if i is not None else {} for i in indices], [
        seg for i, seg in enumerate(segments) if i not in indices
    ]


def _with_task_observations(rows, observations):
    lookup = {row["id"]: row for row in observations}
    for row in rows:
        observed = lookup[row["id"]]
        message = next(msg for msg in observed["messages"] if msg["ref"] == observed["target"])
        if message["role"] != "student" or message["text"] != row["text"] or observed["subject"] != row["subject"]:
            raise ValueError(f"task packet and current-turn input differ: {row['id']}")
        context = dict(row.get("context", {}))
        task = observed.get("task", {})
        # A topical description with no as-of source metadata is not evidence
        # of what the student could see when submitting the target message.
        if (task.get("role") == "original_problem" and task.get("same_task") is True
                and task.get("visible_at_target") == observed["target"]
                and isinstance(task.get("version"), str) and task["version"]
                and isinstance(task.get("text"), str) and 0 < len(task["text"]) <= 1500):
            context.update(task_text=task["text"], task_source="original_problem")
        yield {**row, "context": context}


def evaluate(rows, *, align_spans=False):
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
        context = prepare_context(row["text"], Context(row["subject"], **contextual))
        result = classify(
            row["text"], row.get("visible_reply"), context=context,
            reply_completed=row.get("visible_reply_status", "completed") == "completed",
        )
        segments = result["segments"]
        strata = {"all", row["subject"], "short" if len(row["text"].strip()) <= 8 else "long",
                  "image" if contextual.get("has_image") else "text", *row.get("strata", [])}
        for stratum in strata:
            counts[stratum]["cases"] += 1
        expected_segments = row["expected"]
        expected_fields = set().union(*(expected.keys() for expected in expected_segments)) - {"segment", "span"}
        for field in expected_fields:
            counts[f"field:{field}"]["cases"] += 1
        if align_spans:
            matched, orphan = _align(expected_segments, segments)
        else:
            matched = [
                segments[index] if (index := expected.get("segment", 0)) < len(segments) else {}
                for expected in expected_segments
            ]
            orphan = []
        for expected, prediction in zip(expected_segments, matched):
            index = expected.get("segment", 0)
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
                    stat["gold_known"] += gold_known
                    stat["missed_observation"] += gold_known and not known
                    stat["gold_unknown"] += not gold_known
                    stat["correct_abstain"] += not gold_known and not known
                if (high and actual != gold) or over:
                    errors.append({"id": case_id, "segment": index, "field": field})
        if orphan:
            for predicted in orphan:
                for field in expected_fields:
                    actual = predicted.get(field, UNKNOWN)
                    if actual in (UNKNOWN, "ambiguous", "not_assessed", [], [Label.UNCLEAR]):
                        continue
                    high = predicted["confidence_by_field"].get(field) == "high"
                    if high:
                        errors.append({"id": case_id, "segment": None, "field": field})
                    if field == "labels":
                        for label in set(actual) - {Label.UNCLEAR}:
                            labels[label]["fp"] += 1
                    if field in CRITICAL and isinstance(actual, str) and actual in ATTRIBUTIONS[field]:
                        for stratum in strata | {f"field:{field}"}:
                            counts[stratum]["orphan_critical_attribution"] += 1
                    for stratum in strata | {f"field:{field}"}:
                        counts[stratum]["orphan_predictions"] += 1
                        counts[stratum]["orphan_high"] += high
        if row.get("pair_id"):
            labels_predicted = [set(seg["labels"]) - {Label.UNCLEAR} for seg in segments]
            labels_expected = [set(seg["labels"]) - {Label.UNCLEAR} for seg in expected_segments if "labels" in seg]
            pairs[row["pair_id"]].append((labels_predicted, bool(labels_expected) and labels_predicted == labels_expected))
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
        "alignment": "span" if align_spans else "sequence",
        "rulebook_version": RULEBOOK_VERSION,
        "extractor_version": EXTRACTOR_VERSION,
        "strata": {
            name: {"cases": stat["cases"], "high_precision": rate(stat["high_correct"], stat["high"] + stat["orphan_high"]),
                   "orphan_predictions": stat["orphan_predictions"], "orphan_critical_attribution": stat["orphan_critical_attribution"],
                   "missed_observations": rate(stat["missed_observation"], stat["gold_known"]),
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
        "short_long_pair_agreement": rate(sum(a[0] == b[0] for a, b in comparable), len(comparable)),
        "short_long_pair_both_match_gold": rate(sum(a[1] and b[1] for a, b in comparable), len(comparable)),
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
    parser.add_argument("--align-spans", action="store_true")
    parser.add_argument("--task-observations", type=Path, help="Optional input-only task packets, joined by example ID.")
    args = parser.parse_args()
    with args.jsonl.open(encoding="utf-8") as file:
        rows = (json.loads(line) for line in file if line.strip())
        if args.task_observations:
            with args.task_observations.open(encoding="utf-8") as incoming:
                rows = _with_task_observations(rows, (json.loads(line) for line in incoming if line.strip()))
                report = evaluate(rows, align_spans=args.align_spans)
        else:
            report = evaluate(rows, align_spans=args.align_spans)
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
