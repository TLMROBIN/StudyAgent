import json
from pathlib import Path

import pytest

from scripts.topic_model.weekly_review import assemble, export_labels


def fixture_records():
    records = []
    snapshots = []
    for i in range(12):
        group = f"group-{i//2}"
        row = {
            "event_key": f"request-{i}", "attempt_id": f"attempt-{i}", "text_key": f"text-{i}",
            "context_key": f"context-{i}", "phase": "input_decision", "allowed": i%2==0,
            "source": "laya" if i%2==0 else "classifier", "candidate": True,
            "classifier_called": i%2!=0, "subject": "物理", "input_kind": "ordinary",
        }
        records.extend([row, {**row, "phase": "message_bound", "conversation_key": group,
                             "message_key": f"message-{i}", "conversation_created_at": "2026-12-01T00:00:00"}])
        snapshots.append({"attempt_id": row["attempt_id"], "has_truncated_field": False,
                          "evidence": {"question": f"合力问题{i}"}})
    return records, snapshots


def test_sampling_is_reproducible_and_preserves_group_roles():
    records, snapshots = fixture_records()
    registry = {}
    first, summary = assemble(records, snapshots, registry, seed=42, baseline_size=8, hard_size=4)
    second, _ = assemble(records, snapshots, registry, seed=42, baseline_size=8, hard_size=4)
    assert [r["event_key"] for r in first] == [r["event_key"] for r in second]
    assert summary["logical_input_decisions"] == 12
    assert summary["remote_review_count"] == 6
    assert summary["laya_direct_count"] == 6
    for group in {r["group"] for r in first}:
        assert len({r["purpose"] for r in first if r["group"] == group}) == 1
    for row in first:
        for name, sampling in row["sample_streams"].items():
            assert sampling["probability"] == sampling["selected"] / sampling["population"]


def test_cross_role_duplicates_and_known_training_inputs_are_quarantined():
    records, snapshots = fixture_records()
    registry = {"groups": {"group-0": "train", "group-1": "test"}, "legacy_inputs": {"legacy": True}}
    records[0]["context_key"] = "repeated"
    records[4]["context_key"] = "repeated"
    records[8]["model_input_key"] = "legacy"
    sample, _ = assemble(records, snapshots, registry, seed=42, baseline_size=12, hard_size=0)
    assert all(r["purpose"] == "quarantine" for r in sample if r["group"] in {"group-0", "group-1", "group-2"})


def test_label_export_requires_separate_semantic_and_boundary_labels(tmp_path):
    records, snapshots = fixture_records()
    sample, _ = assemble(records, snapshots, {}, seed=42, baseline_size=12, hard_size=0)
    source = tmp_path / "review.jsonl"
    source.write_text("\n".join(json.dumps(row) for row in sample))
    with pytest.raises(ValueError):
        export_labels(source, tmp_path / "invalid")
    assert not (tmp_path / "invalid").exists()
    for row in sample:
        row.update(label="academic", boundary_label="none", evidence_sufficient=True, label_reason="物理求助")
    source.write_text("\n".join(json.dumps(row) for row in sample))
    counts = export_labels(source, tmp_path / "ready")
    assert sum(counts.values()) == 12
    groups = {}
    for path in (tmp_path / "ready").glob("*.jsonl"):
        for line in path.read_text().splitlines():
            row = json.loads(line)
            assert "text" in row and "context" in row
            assert groups.setdefault(row["group"], path.stem) == path.stem
