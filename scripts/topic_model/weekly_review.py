"""Collect private weekly evidence and assign conversation-isolated dataset roles.

Run inside the backend container. No network requests or model inference occur.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import UTC, datetime, timedelta
import fcntl
import hashlib
import json
import os
from pathlib import Path
import random
import sys
import tempfile


def read_records(directory: Path, start: datetime, end: datetime):
    records = []
    invalid = 0
    for path in sorted(directory.glob("????-??-??.jsonl")):
        for line in path.read_text().splitlines():
            try:
                row = json.loads(line)
                time = datetime.fromisoformat(row["time"])
                if start <= time < end:
                    records.append(row)
            except (ValueError, TypeError, KeyError):
                invalid += 1
    return records, invalid


def dataset_role(group: str, seed: int) -> str:
    bucket = int(hashlib.sha256(f"{seed}|{group}".encode()).hexdigest()[:8], 16) % 100
    if bucket < 70:
        return "train"
    if bucket < 85:
        return "calibration"
    return "test"


def assemble(records: list[dict], snapshots: list[dict], registry: dict, *, seed: int,
             baseline_size: int, hard_size: int, sequence_size: int = 10):
    decisions = []
    bindings = {}
    outcomes = {}
    starts = set()
    for row in records:
        phase = row.get("phase", "input_decision")
        attempt = row.get("attempt_id", row.get("event_key"))
        if phase == "request_start":
            starts.add(attempt)
        elif phase == "message_bound":
            bindings[attempt] = row
        elif phase == "request_end":
            outcomes[attempt] = row
        elif phase == "input_decision" and row.get("source") != "smoke":
            decisions.append(row)
    # The last input decision is the logical-request result. Attempts remain in coverage.
    logical = {}
    for row in decisions:
        logical[row["event_key"]] = row
    evidence = {row["attempt_id"]: row for row in snapshots if "attempt_id" in row}
    pool = []
    assignments = registry.setdefault("groups", {})
    known_texts = registry.setdefault("texts", {})
    quarantined = set(registry.get("quarantined_groups", []))
    for key, row in sorted(logical.items()):
        attempt = row.get("attempt_id", key)
        bound = bindings.get(attempt, {})
        group = bound.get("conversation_key") or row.get("conversation_key") or row["text_key"]
        created = bound.get("conversation_created_at")
        created_time = datetime.fromisoformat(created) if created else None
        if created_time is not None and created_time.tzinfo is None:
            created_time = created_time.replace(tzinfo=UTC)
        legacy = created_time is not None and created_time < datetime(2026, 11, 30, tzinfo=UTC)
        role = assignments.setdefault(group, "train" if legacy else dataset_role(group, seed))
        content_key = row.get("context_key") or row["text_key"]
        previous = known_texts.get(content_key)
        previous_role = previous.get("purpose") if previous else None
        # A duplicate across dataset roles is still eligible for traffic estimates,
        # but cannot enter training or final evaluation.
        conflict = previous_role is not None and previous_role != role
        legacy_match = row.get("model_input_key") in registry.get("legacy_inputs", {})
        unbound_existing = group == (bound.get("conversation_key") or row.get("conversation_key")) and created is None
        if legacy_match or unbound_existing:
            quarantined.add(group)
        if conflict:
            quarantined.update((group, previous["group"]))
        known_texts.setdefault(content_key, {"purpose": role, "group": group})
        snapshot = evidence.get(attempt)
        pool.append({
            "event_key": key, "attempt_id": attempt, "group": group,
            "purpose": "quarantine" if conflict else role,
            "seen_text": previous_role is not None, "decision": row,
            "binding": bound, "outcome": outcomes.get(attempt),
            "snapshot": snapshot, "label": None, "boundary_label": None,
            "evidence_sufficient": None, "label_reason": None,
        })
    registry["quarantined_groups"] = sorted(quarantined)
    for row in pool:
        if row["group"] in quarantined:
            row["purpose"] = "quarantine"
    rng = random.Random(seed)
    baseline = rng.sample(pool, min(baseline_size, len(pool)))
    hard_pool = []
    for row in pool:
        d = row["decision"]
        score, threshold = d.get("laya_score"), d.get("laya_threshold")
        near = isinstance(score, (int, float)) and isinstance(threshold, (int, float)) and abs(score-threshold) <= 0.05
        if not d.get("allowed") or d.get("input_kind") == "contextual" or d.get("has_image") or near:
            hard_pool.append(row)
    # Independently sampled streams may overlap. Their denominators remain separate.
    hard = rng.sample(hard_pool, min(hard_size, len(hard_pool)))
    result = {}
    for name, selected, population in (("baseline", baseline, len(pool)), ("hard", hard, len(hard_pool))):
        probability = len(selected) / population if population else 0
        for row in selected:
            item = result.setdefault(row["event_key"], {**row, "sample_streams": {}})
            item["sample_streams"][name] = {"population": population, "selected": len(selected), "probability": probability}
    sequence_groups = sorted({r["group"] for r in hard_pool if r["binding"].get("conversation_key")})
    selected_groups = rng.sample(sequence_groups, min(sequence_size, len(sequence_groups)))
    for row in pool:
        if row["group"] in selected_groups:
            item = result.setdefault(row["event_key"], {**row, "sample_streams": {}})
            item["sample_streams"]["sequence"] = {
                "sampling_unit": "conversation", "population": len(sequence_groups),
                "selected": len(selected_groups),
                "probability": len(selected_groups) / len(sequence_groups),
            }
    candidate = [r for r in pool if r["decision"].get("candidate")]
    summary = {
        "request_starts": len(starts), "decision_attempts": len(decisions),
        "started_without_end": len(starts - outcomes.keys()),
        "logical_input_decisions": len(pool), "ended_attempts": len(outcomes),
        "ended_without_input_decision": sum(not r.get("input_decision_recorded") for r in outcomes.values()),
        "sources": dict(Counter(r["decision"].get("source") for r in pool)),
        "missing_snapshots": sum(r["snapshot"] is None for r in pool),
        "missing_message_binding": sum(not r["binding"].get("message_key") for r in pool),
        "candidate_count": len(candidate),
        "remote_review_count": sum(bool(r["decision"].get("classifier_called")) for r in candidate),
        "laya_direct_count": sum(r["decision"].get("source") == "laya" for r in candidate),
        "first_visible_observed": sum(r["outcome"] is not None and r["outcome"].get("first_visible_ms") is not None for r in pool),
        "dataset_roles": dict(Counter(r["purpose"] for r in pool)),
        "baseline_sample": len(baseline), "hard_sample": len(hard),
        "sequence_conversations": len(selected_groups), "unique_sample": len(result),
    }
    return list(result.values()), summary


def export_labels(path: Path, out: Path):
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    allowed = {"academic", "off_topic", "skip"}
    partitions = {name: [] for name in ("train", "calibration", "test")}
    groups = {}
    for row in rows:
        if row.get("label") not in allowed or not isinstance(row.get("evidence_sufficient"), bool):
            raise ValueError("Every sample needs a semantic label and evidence_sufficient boolean")
        if not isinstance(row.get("label_reason"), str) or not row["label_reason"].strip():
            raise ValueError("Every sample needs a review reason")
        if not isinstance(row.get("boundary_label"), str):
            raise ValueError("Every sample needs a separate boundary_label")
        if row["label"] == "skip" or not row["evidence_sufficient"]:
            continue
        purpose = row["purpose"]
        if purpose not in partitions:
            continue
        if not row.get("snapshot"):
            continue
        group = row["group"]
        if group in groups and groups[group] != purpose:
            raise ValueError("Conversation crosses dataset roles")
        groups[group] = purpose
        evidence = row["snapshot"]["evidence"]
        wire = evidence.get("laya_payload")
        if wire is None and row["decision"].get("input_kind") == "contextual":
            continue
        partitions[purpose].append({
            **row, "subject": row["decision"]["subject"],
            "text": wire["text"] if wire else evidence["question"],
            "context": wire.get("context", "") if wire else "",
            "source": "prod", "source_detail": "weekly_review",
            "sample_key": row["event_key"], "sample_id": row["event_key"],
            "current_decision": "completed" if row["decision"]["allowed"] else "blocked",
            "label_source": "explicit_semantic_review",
        })
    if out.exists():
        raise FileExistsError("Choose a new partition output directory")
    out.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as temporary:
        staging = Path(temporary) / "ready"
        staging.mkdir(mode=0o700)
        for purpose, data in partitions.items():
            target = staging / f"{purpose}.jsonl"
            target.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in data))
            target.chmod(0o600)
        staging.rename(out)
    return {key: len(value) for key, value in partitions.items()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, default=Path("data/topic-decisions"))
    parser.add_argument("--start", type=datetime.fromisoformat)
    parser.add_argument("--end", type=datetime.fromisoformat)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--seed", type=int, default=20261130)
    parser.add_argument("--baseline-size", type=int, default=200)
    parser.add_argument("--hard-size", type=int, default=100)
    parser.add_argument("--sequence-size", type=int, default=10)
    parser.add_argument("--labels", type=Path)
    parser.add_argument("--legacy-states", action="append", default=[], help="Prior Laya JSONL training file, or - for stdin")
    args = parser.parse_args()
    os.umask(0o077)
    if args.labels:
        print(json.dumps(export_labels(args.labels, args.out)))
        return
    if not args.start or not args.end or args.start.tzinfo is None or args.end.tzinfo is None or args.start >= args.end:
        parser.error("--start/--end require ordered timezone-aware ISO times")
    if min(args.baseline_size, args.hard_size, args.sequence_size) < 0:
        parser.error("sample sizes must be nonnegative")
    if not args.directory.is_dir() or not os.access(args.directory, os.R_OK | os.X_OK):
        parser.error("Audit directory is unreadable; run inside the backend container")
    extended, invalid = read_records(args.directory, args.start, args.end + timedelta(hours=1))
    window = [r for r in extended if datetime.fromisoformat(r["time"]) < args.end]
    window_attempts = {r.get("attempt_id") for r in window}
    records = window + [
        r for r in extended if datetime.fromisoformat(r["time"]) >= args.end
        and r.get("attempt_id") in window_attempts
        and r.get("phase") in {"message_bound", "request_end"}
    ]
    snapshots, invalid_snapshots = read_records(args.directory / "review", args.start - timedelta(hours=1), args.end)
    args.out.mkdir(mode=0o700, parents=True, exist_ok=True)
    manifest_path = args.out / "manifest.json"
    if manifest_path.exists():
        parser.error("output already has a frozen sample; choose a new output directory")
    registry_path = args.directory / "dataset-registry.json"
    with (args.directory / ".dataset-registry.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        registry = json.loads(registry_path.read_text()) if registry_path.exists() else {}
        sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
        from backend.services.topic_decision_audit import _key
        legacy_inputs = registry.setdefault("legacy_inputs", {})
        for source in args.legacy_states:
            lines = sys.stdin if source == "-" else Path(source).read_text().splitlines()
            for line in lines:
                state = json.loads(line)["state"]
                legacy_inputs[_key("laya-input|" + "".join(state.split()).lower())] = True
        sample, summary = assemble(records, snapshots, registry, seed=args.seed,
                                   baseline_size=args.baseline_size, hard_size=args.hard_size, sequence_size=args.sequence_size)
        manifest = {
            "start": args.start.isoformat(), "end": args.end.isoformat(), "seed": args.seed,
            "assignment_before_labeling": True, "lifecycle_grace_seconds": 3600, "invalid_records": invalid,
            "invalid_snapshots": invalid_snapshots, **summary,
        }
        for filename, selected in (
            ("review.jsonl", [r for r in sample if r["purpose"] != "test"]),
            ("sealed-test-review.jsonl", [r for r in sample if r["purpose"] == "test"]),
        ):
            (args.out / filename).write_text("".join(json.dumps(r, ensure_ascii=False)+"\n" for r in selected))
        manifest["test_held_back_from_primary_review"] = True
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2))
        temporary = registry_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(registry, sort_keys=True))
        temporary.replace(registry_path)
    print(json.dumps(manifest, ensure_ascii=False))


if __name__ == "__main__":
    main()
