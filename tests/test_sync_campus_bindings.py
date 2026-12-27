from datetime import UTC, datetime
import json
import sqlite3
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from backend.database import Base
from backend.models.user import CampusIdentity, CampusRosterStudent, Classroom, User, UserRole
from backend.scripts import sync_campus_bindings as sync


@pytest.fixture
def database(tmp_path):
    path = tmp_path / "synthetic-roster.sqlite"
    engine = create_engine(f"sqlite:///{path}")
    Base.metadata.create_all(engine)
    yield path, engine
    engine.dispose()


def row(**overrides):
    return dict(campus_school_id="synthetic", external_id="test-id", number="001", name="合成学生",
                grade_level=1, class_name="1班") | overrides


def test_preview_apply_upgrade_and_snapshot(database, tmp_path, monkeypatch, capsys):
    path, engine = database
    with Session(engine) as db:
        user = User(username="existing", full_name="合成学生", role=UserRole.STUDENT, password_hash="inert")
        db.add(user)
        db.flush()
        db.add(CampusIdentity(school_id="synthetic", number="001", user_id=user.id))
        db.commit()
        original_id = user.id
    source = tmp_path / "audited.json"
    source.write_text(json.dumps([
        row(), row(number="002", external_id="test-2", name="合成乙", grade_level="高二"),
        row(number="003", external_id="test-3", name="合成丙", grade_level=3, class_name="2 班"),
    ]), encoding="utf-8")
    backup = tmp_path / "rollback.sqlite"
    args = ["sync", "--input", str(source), "--db", str(path), "--exclude-classes", "2班",
            "--rollback-out", str(backup)]
    monkeypatch.setattr(sync, "get_settings", lambda: SimpleNamespace(
        campus_sso_school_id="synthetic", sqlalchemy_database_url=f"sqlite:///{path}",
    ))
    monkeypatch.setattr("sys.argv", args[:3] + args[5:])
    assert sync.main() == 0
    payload = capsys.readouterr().out
    assert "合成" not in payload and "test-id" not in payload
    report = json.loads(payload)
    assert report["status"] == "dry_run"
    assert report["grades"]["1"]["bindings_upgraded"] == 1
    assert report["grades"]["1"]["users_claimed"] == 1
    assert report["grades"]["2"]["users_created"] == 1
    assert report["grades"]["3"]["skipped"] == 1
    assert not backup.exists()
    with Session(engine) as db:
        assert db.scalar(select(Classroom)) is None
        assert db.scalar(select(CampusIdentity)).external_id is None

    monkeypatch.setattr("sys.argv", args + ["--apply"])
    assert sync.main() == 0
    assert json.loads(capsys.readouterr().out)["status"] == "applied"
    assert backup.stat().st_mode & 0o777 == 0o600
    with sqlite3.connect(backup) as before:
        assert before.execute("SELECT external_id FROM campus_identities").fetchall() == [(None,)]
    with Session(engine) as db:
        assert db.get(User, original_id).classroom.grade == 1
        assert len(db.scalars(select(CampusRosterStudent)).all()) == 2
        assert len(db.scalars(select(Classroom)).all()) == 2
        assert db.scalar(select(CampusIdentity).where(CampusIdentity.number == "001")).external_id == "test-id"
    rerun = sync.sync_bindings([row()], path, apply=True)
    assert rerun[1]["skipped"] == 1


@pytest.mark.parametrize("kind", ["number", "external", "multiple", "inactive", "graduated", "duplicate"])
def test_any_conflict_rolls_back_independent_creations(database, tmp_path, kind):
    path, engine = database
    conflict = row(number="999", external_id="test-conflict", name="冲突测试")
    with Session(engine) as db:
        if kind in {"number", "external"}:
            user = User(username="bound", full_name="冲突测试", role=UserRole.STUDENT, password_hash="inert")
            db.add(user)
            db.flush()
            db.add(CampusIdentity(
                school_id="synthetic", user_id=user.id, number="999" if kind == "number" else "888",
                external_id="other" if kind == "number" else "test-conflict",
            ))
        elif kind != "duplicate":
            db.add(User(username="candidate", student_no="999", full_name="冲突测试", role=UserRole.STUDENT,
                        password_hash="inert", is_active=kind != "inactive", graduated_at=(
                            datetime.now(UTC) if kind == "graduated" else None
                        )))
            if kind == "multiple":
                db.add(User(username="999", full_name="冲突测试", role=UserRole.STUDENT, password_hash="inert"))
        db.commit()
    entries = [row(), conflict if kind != "duplicate" else row(external_id="other")]
    backup = tmp_path / "blocked.sqlite"
    report = sync.sync_bindings(entries, path, apply=True, rollback_out=backup)
    assert report[1]["conflicts"] == 1 and not backup.exists()
    with Session(engine) as db:
        assert db.scalar(select(Classroom)) is None
        assert db.scalar(select(CampusRosterStudent)) is None
        assert db.scalar(select(CampusIdentity).where(CampusIdentity.number == "001")) is None
