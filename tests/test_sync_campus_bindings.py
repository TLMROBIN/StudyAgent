from datetime import UTC, datetime
import json
import sqlite3
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from backend.database import Base
from backend.grade_utils import effective_promotion_year
from backend.models.user import CampusIdentity, CampusRosterStudent, Classroom, User, UserRole
from backend.scripts import sync_campus_bindings as sync
from backend.services.campus_sso import campus_student_username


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


@pytest.mark.parametrize("db_grade", [2, "高二"])
def test_grade_prefixed_label_reuses_classroom(database, db_grade):
    path, engine = database
    with Session(engine) as db, db.begin():
        room = Classroom(grade=db_grade, name="5")
        db.add(room)
        db.flush()
        room_id = room.id

    report = sync.sync_bindings([row(grade_level=2, class_name="高二5班")], path, apply=True)
    assert report[2]["classrooms_created"] == 0 and report[2]["bindings_created"] == 1
    with Session(engine) as db:
        assert [room.id for room in db.scalars(select(Classroom))] == [room_id]
        assert db.scalar(select(CampusRosterStudent)).classroom_id == room_id
        student = db.scalar(select(User))
        assert student.classroom_id == room_id and student.grade == 2


@pytest.mark.parametrize("occupancy", ["users", "roster", "empty", "both"])
def test_canonical_classroom_ambiguity_fails_closed(database, occupancy):
    path, engine = database
    with Session(engine) as db, db.begin():
        primary = Classroom(grade="高二", name="2")
        other = Classroom(grade=2, name="2班")
        db.add_all([primary, other])
        db.flush()
        primary_id = primary.id
        if occupancy in ("users", "both"):
            db.add(User(username="occupant", full_name="合成人员", classroom=primary,
                        role=UserRole.STUDENT, password_hash="inert"))
        if occupancy in ("roster", "both"):
            db.add(CampusRosterStudent(
                school_id="synthetic", number="200", full_name="合成人员",
                classroom=other if occupancy == "both" else primary,
            ))
    report = sync.sync_bindings([
        row(number="100", external_id="prior", name="合成甲", class_name="高一1班"),
        row(grade_level=2, class_name="高二2班"),
    ], path, apply=True)
    conflict = occupancy in ("empty", "both")
    assert report[2]["conflicts"] == int(conflict)
    with Session(engine) as db:
        assert db.query(Classroom).count() == (2 if conflict else 3)
        student = db.get(CampusRosterStudent, ("synthetic", "001"))
        if conflict:
            assert student is None and db.scalar(select(CampusIdentity)) is None
        else:
            assert student.classroom_id == primary_id


@pytest.mark.parametrize("unique", [True, False, 1, None, "true"])
def test_only_boolean_unique_name_flag_is_accepted(database, unique):
    path, engine = database
    report = sync.sync_bindings([row(unique_name_in_class=unique)], path, apply=True)
    accepted = type(unique) is bool
    assert report[1]["conflicts"] == int(not accepted)
    with Session(engine) as db:
        assert (db.scalar(select(CampusIdentity)) is not None) == accepted


def test_expected_school_is_checked_before_exclusions(database, tmp_path, monkeypatch, capsys):
    path, engine = database
    source = tmp_path / "audited.json"
    source.write_text(json.dumps([
        row(), row(number="002", external_id="another", class_name="高二3班",
                   grade_level=2, campus_school_id="wrong"),
    ]), encoding="utf-8")
    monkeypatch.setattr(sync, "get_settings", lambda: SimpleNamespace(campus_sso_school_id=""))
    monkeypatch.setattr("sys.argv", [
        "sync", "--input", str(source), "--db", str(path), "--apply",
        "--expected-school-id", "synthetic", "--exclude-classes", "3班",
    ])
    assert sync.main() == 2
    assert json.loads(capsys.readouterr().out)["grades"]["2"]["conflicts"] == 1
    with Session(engine) as db:
        assert db.scalar(select(Classroom)) is None


@pytest.mark.parametrize(("class_name", "exclusions"), [
    ("高三1班", []),
    ("高三1班", ["--exclude-classes", "高三1班"]),
    ("　高 三１班　", ["--exclude-classes", "高 三１班"]),
])
def test_class_grade_conflict_rolls_back_before_exclusions(database, tmp_path, monkeypatch, capsys,
                                                          class_name, exclusions):
    path, _ = database
    before = path.read_bytes()
    source = tmp_path / "audited.json"
    source.write_text(json.dumps([
        row(),
        row(number="002", external_id="another", name="合成乙", grade_level="高二", class_name=class_name),
    ]), encoding="utf-8")
    backup = tmp_path / "rollback.sqlite"
    monkeypatch.setattr(sync, "get_settings", lambda: SimpleNamespace(campus_sso_school_id="synthetic"))
    monkeypatch.setattr("sys.argv", [
        "sync", "--input", str(source), "--db", str(path), "--apply", "--rollback-out", str(backup), *exclusions,
    ])

    assert sync.main() == 2
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "rolled_back"
    assert report["grades"]["1"]["bindings_created"] == 1
    assert report["grades"]["2"]["conflicts"] == 1
    assert report["grades"]["2"]["skipped"] == 0
    assert path.read_bytes() == before and not backup.exists()


@pytest.mark.parametrize(("grade", "stored_name", "input_name"), [
    (1, "1班", "1班"),
    (2, "1", "1"),
    (3, "1班", "1班"),
    (2, "1", "高二1班"),
])
def test_class_grade_check_keeps_valid_classroom_names(database, grade, stored_name, input_name):
    path, engine = database
    with Session(engine) as db, db.begin():
        db.add(Classroom(grade=grade, name=stored_name))

    report = sync.sync_bindings([row(grade_level=grade, class_name=input_name)], path, apply=True)
    assert report[grade]["conflicts"] == report[grade]["classrooms_created"] == 0
    assert report[grade]["bindings_created"] == 1
    with Session(engine) as db:
        assert db.scalar(select(CampusRosterStudent)).classroom_id == db.scalar(select(Classroom)).id


def test_failed_commit_removes_only_new_snapshot(database, tmp_path, monkeypatch):
    from sqlalchemy.exc import OperationalError

    path, engine = database
    snapshot = tmp_path / "rollback.sqlite"

    def fail_commit(_):
        assert snapshot.exists()
        raise OperationalError("commit", None, RuntimeError())

    monkeypatch.setattr(Session, "commit", fail_commit)
    with pytest.raises(OperationalError):
        sync.sync_bindings([row()], path, apply=True, rollback_out=snapshot)
    assert not snapshot.exists()
    with Session(engine) as db:
        assert db.scalar(select(Classroom)) is None
    snapshot.write_bytes(b"existing")
    with pytest.raises(FileExistsError):
        sync.sync_bindings([row()], path, apply=True, rollback_out=snapshot)
    assert snapshot.read_bytes() == b"existing"


@pytest.mark.parametrize("uppercase_redundant_username", [False, True])
def test_redundant_inactive_campus_user_is_ignored_without_mutation(database, uppercase_redundant_username):
    path, engine = database
    campus_username = campus_student_username("synthetic", "test-id")
    redundant_username = campus_username.upper() if uppercase_redundant_username else campus_username
    promotion_year = effective_promotion_year()
    with Session(engine) as db, db.begin():
        room = Classroom(grade=3, name="1班")
        db.add(room)
        db.flush()
        bound_user = User(
            username="existing-001",
            student_no="001",
            full_name="合成学生",
            role=UserRole.STUDENT,
            password_hash="inert-bound",
            grade=3,
            last_grade_promotion_year=promotion_year,
            classroom=room,
            is_active=True,
        )
        redundant_user = User(
            username=redundant_username,
            full_name="冗余旧号",
            role=UserRole.STUDENT,
            password_hash="inert-redundant",
            grade=None,
            classroom_id=None,
            is_active=False,
        )
        db.add_all([bound_user, redundant_user])
        db.flush()
        db.add(CampusIdentity(school_id="synthetic", external_id="test-id", number="001", user_id=bound_user.id))
        db.add(CampusRosterStudent(school_id="synthetic", number="001", full_name="合成学生", classroom=room))
        bound_id = bound_user.id
        redundant_id = redundant_user.id

    report = sync.sync_bindings([row(grade_level=3, class_name="高三1班")], path, apply=True)
    assert report[3]["conflicts"] == 0
    assert report[3]["skipped"] == 1
    assert all(report[3][k] == 0 for k in sync.COUNTS if k != "skipped")
    with Session(engine) as db:
        kept_redundant = db.get(User, redundant_id)
        assert kept_redundant is not None
        assert kept_redundant.username == redundant_username
        assert kept_redundant.full_name == "冗余旧号"
        assert kept_redundant.password_hash == "inert-redundant"
        assert kept_redundant.is_active is False
        assert kept_redundant.grade is None
        assert kept_redundant.classroom_id is None
        identities = db.scalars(select(CampusIdentity)).all()
        assert len(identities) == 1 and identities[0].user_id == bound_id


@pytest.mark.parametrize("case", [
    "extra_active",
    "extra_has_identity",
    "extra_has_grade",
    "extra_has_classroom",
    "extra_wrong_username",
    "bound_inactive",
    "bound_not_student",
    "binding_external_none",
    "binding_external_mismatch",
    "third_conflicting_user",
    "downstream_roster_mismatch",
])
def test_redundant_user_ambiguity_fails_closed_and_rolls_back(database, tmp_path, case):
    path, engine = database
    campus_username = campus_student_username("synthetic", "test-id")
    promotion_year = effective_promotion_year()
    with Session(engine) as db, db.begin():
        room = Classroom(grade=3, name="1班")
        db.add(room)
        db.flush()
        bound_user = User(
            username="existing-001",
            student_no="001",
            full_name="合成学生",
            role=UserRole.TEACHER if case == "bound_not_student" else UserRole.STUDENT,
            password_hash="inert-bound",
            grade=3,
            last_grade_promotion_year=promotion_year,
            classroom=room,
            is_active=(case != "bound_inactive"),
        )
        redundant_user = User(
            username="001" if case == "extra_wrong_username" else campus_username,
            full_name="冗余旧号",
            role=UserRole.STUDENT,
            password_hash="inert-redundant",
            grade=3 if case == "extra_has_grade" else None,
            classroom_id=room.id if case == "extra_has_classroom" else None,
            is_active=(case == "extra_active"),
        )
        db.add_all([bound_user, redundant_user])
        db.flush()
        if case == "third_conflicting_user":
            db.add(User(
                username="001",
                full_name="第三方冲突号",
                role=UserRole.STUDENT,
                password_hash="inert-third",
                is_active=True,
            ))
        binding_external = (
            None if case == "binding_external_none"
            else "other-external-id" if case == "binding_external_mismatch"
            else "test-id"
        )
        db.add(CampusIdentity(
            school_id="synthetic",
            external_id=binding_external,
            number="001",
            user_id=bound_user.id,
        ))
        if case == "extra_has_identity":
            db.add(CampusIdentity(
                school_id="other-school",
                external_id="unrelated-ext",
                number="888",
                user_id=redundant_user.id,
            ))
        db.add(CampusRosterStudent(
            school_id="synthetic",
            number="001",
            full_name="名册姓名不匹配" if case == "downstream_roster_mismatch" else "合成学生",
            classroom=room,
        ))

    before = path.read_bytes()
    backup = tmp_path / "blocked.sqlite"
    report = sync.sync_bindings([
        row(number="002", external_id="valid-other", name="合成乙", grade_level=1, class_name="1班"),
        row(grade_level=3, class_name="高三1班"),
    ], path, apply=True, rollback_out=backup)
    assert report[3]["conflicts"] == 1
    assert report[3]["skipped"] == 0
    assert not backup.exists()
    assert path.read_bytes() == before
