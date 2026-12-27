"""Preview or apply an audited JSON array of campus student bindings on SQLite."""

import argparse
from collections import Counter
from contextlib import closing
import json
import os
from pathlib import Path
import re
import sqlite3
from unicodedata import normalize

from sqlalchemy import URL, create_engine, func, or_, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from backend.config import get_settings
from backend.grade_utils import HIGH_SCHOOL_GRADE_LABELS, effective_promotion_year
from backend.models.user import CampusIdentity, CampusRosterStudent, Classroom, User, UserRole
from backend.services.campus_sso import campus_student_username, new_campus_user
from backend.services.integration_protocol import Fault, parse


COUNTS = (
    "classrooms_created", "roster_created", "roster_placed", "users_created", "users_claimed", "users_placed",
    "bindings_upgraded", "bindings_created", "skipped", "conflicts",
)
LIMITS = dict(campus_school_id=128, external_id=128, number=64, name=64, class_name=50)
REQUIRED_FIELDS = LIMITS.keys() | {"grade_level"}
GRADES = {str(grade): grade for grade in HIGH_SCHOOL_GRADE_LABELS}
GRADES.update({label: grade for grade, label in HIGH_SCHOOL_GRADE_LABELS.items()})


def class_key(name, grade):
    name = normalize("NFKC", name).strip()
    name = name.removeprefix(HIGH_SCHOOL_GRADE_LABELS[grade]).strip()
    match = re.fullmatch(r"([1-9][0-9]*)\s*班?", name)
    return match[1] if match else name


def verified_text(value, limit, *, normalize_label=False):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError
    if normalize_label:
        value = normalize("NFKC", value).strip()
    if not value or len(value) > limit or any(ord(char) < 32 for char in value):
        raise ValueError
    return value


def _is_redundant_inactive_campus_user(db, candidate, campus_username):
    return (
        candidate.is_active is False
        and candidate.grade is None
        and candidate.classroom_id is None
        and bool(candidate.username)
        and candidate.username.lower() == campus_username.lower()
        and db.scalar(
            select(func.count(CampusIdentity.id)).where(CampusIdentity.user_id == candidate.id)
        ) == 0
    )


def sync_student(db, entry, grade):
    school = entry["campus_school_id"]
    external = entry["external_id"]
    number = entry["number"]
    name = entry["name"]
    classroom_label = entry["class_name"]
    username = campus_student_username(school, external)
    counts = Counter()

    bindings = db.scalars(select(CampusIdentity).where(
        CampusIdentity.school_id == school,
        or_(CampusIdentity.number == number, CampusIdentity.external_id == external),
    )).all()
    if len(bindings) > 1:
        raise ValueError
    binding = bindings[0] if bindings else None
    if binding and (binding.number != number or binding.external_id not in (None, external)):
        raise ValueError

    user_matches = [
        User.student_no == number,
        func.lower(User.username).in_([number.lower(), username.lower()]),
    ]
    if binding:
        user_matches.append(User.id == binding.user_id)
    users = db.scalars(select(User).where(or_(*user_matches))).all()
    if len(users) > 1 and binding and binding.external_id == external:
        bound_user = next((candidate for candidate in users if candidate.id == binding.user_id), None)
        others = [candidate for candidate in users if bound_user is not None and candidate.id != bound_user.id]
        if (
            bound_user is not None
            and bound_user.role == UserRole.STUDENT
            and bound_user.is_active is True
            and others
            and all(_is_redundant_inactive_campus_user(db, other, username) for other in others)
        ):
            users = [bound_user]
    if len(users) > 1 or (binding and not users):
        raise ValueError
    user = users[0] if users else None
    promotion_year = effective_promotion_year()
    if user and (
        user.role != UserRole.STUDENT or not user.is_active or user.graduated_at is not None
        or normalize("NFKC", user.full_name).strip() != name
        or (user.grade is not None and GRADES.get(str(user.grade)) != grade)
        or (user.grade is not None and user.last_grade_promotion_year is not None
            and user.last_grade_promotion_year < promotion_year)
        or (not binding and user.student_no not in (None, number))
        or db.scalar(select(CampusIdentity.id).where(
            CampusIdentity.user_id == user.id,
            CampusIdentity.id != (binding.id if binding else 0),
        ).limit(1)) is not None
    ):
        raise ValueError
    if not user and db.scalar(select(User.id).where(
        User.role == UserRole.STUDENT, User.full_name == name,
        ~select(CampusIdentity.id).where(CampusIdentity.user_id == User.id).exists(),
    ).limit(1)) is not None:
        raise ValueError

    key = class_key(classroom_label, grade)
    if not key:
        raise ValueError
    grade_label = HIGH_SCHOOL_GRADE_LABELS[grade]
    classrooms = db.scalars(select(Classroom).where(Classroom.grade.in_((grade, str(grade), grade_label)))).all()
    rooms = [room for room in classrooms if class_key(room.name, grade) == key]
    if len(rooms) > 1:
        occupied = db.scalars(select(Classroom).where(
            Classroom.id.in_([room.id for room in rooms]),
            or_(
                select(User.id).where(User.classroom_id == Classroom.id).exists(),
                select(CampusRosterStudent.number).where(CampusRosterStudent.classroom_id == Classroom.id).exists(),
            ),
        )).all()
        if len(occupied) != 1:
            raise ValueError
        rooms = occupied
    room = rooms[0] if rooms else None
    roster = db.get(CampusRosterStudent, (school, number))
    if roster and (
        normalize("NFKC", roster.full_name).strip() != name
        or (roster.classroom_id is not None and (room is None or roster.classroom_id != room.id))
    ):
        raise ValueError
    if user and user.classroom_id is not None and (room is None or user.classroom_id != room.id):
        raise ValueError

    if room is None:
        room_name = (key if grade == 2 else f"{key}班") if key.isascii() and key.isdecimal() else classroom_label
        room = Classroom(grade=classrooms[0].grade if classrooms else grade, name=room_name)
        db.add(room)
        counts["classrooms_created"] += 1
    if roster is None:
        db.add(CampusRosterStudent(school_id=school, number=number, full_name=name, classroom=room))
        counts["roster_created"] += 1
    elif roster.classroom_id is None:
        roster.classroom = room
        counts["roster_placed"] += 1

    if user is None:
        user = new_campus_user(username, name, UserRole.STUDENT, room)
        user.grade = grade
        db.add(user)
        db.flush()
        counts["users_created"] += 1
    else:
        if user.classroom_id is None or user.grade is None or user.last_grade_promotion_year is None:
            user.classroom = room
            user.grade = grade
            user.last_grade_promotion_year = promotion_year
            counts["users_placed"] += 1
        if not binding or binding.external_id is None:
            counts["users_claimed"] += 1
    if binding is None:
        db.add(CampusIdentity(school_id=school, external_id=external, number=number, user_id=user.id))
        counts["bindings_created"] += 1
    elif binding.external_id is None:
        binding.external_id = external
        counts["bindings_upgraded"] += 1
    if not counts:
        counts["skipped"] += 1
    db.flush()
    return counts


def backup_database(database, output):
    # The writer holds BEGIN IMMEDIATE. This read connection snapshots its committed predecessor.
    fd = os.open(output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)
    try:
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as source, \
             closing(sqlite3.connect(output)) as destination:
            source.backup(destination)
    except BaseException:
        output.unlink()
        raise


def sync_bindings(rows, database, *, apply=False, excluded=(), rollback_out=None, school_id="", expected_school_id=None):
    totals = {grade: Counter(dict.fromkeys(COUNTS, 0))
              for grade in HIGH_SCHOOL_GRADE_LABELS}
    totals["unknown"] = Counter(conflicts=0)
    if not isinstance(rows, list) or not rows:
        totals["unknown"]["conflicts"] += 1
        return totals

    seen_numbers, seen_external = set(), set()
    engine = create_engine(URL.create("sqlite", database=str(database)), hide_parameters=True)
    try:
        with Session(engine) as db:
            db.execute(text("PRAGMA foreign_keys=ON"))
            db.execute(text("BEGIN IMMEDIATE"))
            for entry in rows:
                grade = GRADES.get(str(entry.get("grade_level"))) if isinstance(entry, dict) else None
                counts = totals[grade or "unknown"]
                try:
                    if (grade is None or not REQUIRED_FIELDS <= entry.keys()
                            or entry.keys() - REQUIRED_FIELDS - {"unique_name_in_class"}
                            or type(entry.get("unique_name_in_class", False)) is not bool):
                        raise ValueError
                    fields = {key: verified_text(entry[key], limit, normalize_label=key in {"name", "class_name"})
                              for key, limit in LIMITS.items()}
                    school = fields["campus_school_id"]
                    if (school_id and school_id != school) or (expected_school_id is not None and expected_school_id != school):
                        raise ValueError
                    class_name = fields["class_name"]
                    prefix = "".join(class_name.split())[:2]
                    if prefix in HIGH_SCHOOL_GRADE_LABELS.values() and prefix != HIGH_SCHOOL_GRADE_LABELS[grade]:
                        raise ValueError
                    if class_key(class_name, grade) in {class_key(name, grade) for name in excluded}:
                        counts["skipped"] += 1
                        continue
                    number = (school, fields["number"])
                    external = (school, fields["external_id"])
                    if number in seen_numbers or external in seen_external:
                        raise ValueError
                    seen_numbers.add(number)
                    seen_external.add(external)
                    with db.begin_nested():
                        changes = sync_student(db, fields, grade)
                    counts.update(changes)
                except (ValueError, IntegrityError):
                    counts["conflicts"] += 1
            if apply and not any(counts["conflicts"] for counts in totals.values()):
                if rollback_out is not None:
                    backup_database(database, rollback_out)
                try:
                    db.commit()
                except BaseException:
                    if rollback_out is not None:
                        rollback_out.unlink(missing_ok=True)
                    raise
            else:
                db.rollback()
    finally:
        engine.dispose()
    return totals


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--db", type=Path, help="Existing SQLite database path")
    parser.add_argument("--expected-school-id", help="Require every row to belong to this school")
    parser.add_argument("--exclude-classes", nargs="+", default=[], metavar="CLASS")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Report counts and roll back (default)")
    mode.add_argument("--apply", action="store_true", help="Commit only if every row passes")
    parser.add_argument("--rollback-out", type=Path, help="New mode-0600 pre-apply SQLite snapshot")
    args = parser.parse_args()
    try:
        settings = get_settings()
        database = args.db
        if database is None:
            url = make_url(settings.sqlalchemy_database_url)
            if url.get_backend_name() != "sqlite" or not url.database:
                raise ValueError
            database = Path(url.database)
        database = database.resolve(strict=True)
        if not database.is_file():
            raise ValueError
        excluded = {name for option in args.exclude_classes for name in option.split(",")}
        totals = sync_bindings(
            parse(args.input.read_bytes()), database, apply=args.apply, excluded=excluded,
            rollback_out=args.rollback_out, school_id=settings.campus_sso_school_id,
            expected_school_id=args.expected_school_id,
        )
    except (Fault, OSError, ValueError, SQLAlchemyError, sqlite3.Error):
        totals = {"unknown": Counter(conflicts=1)}
    conflict = any(counts["conflicts"] for counts in totals.values())
    status = "rolled_back" if conflict else "applied" if args.apply else "dry_run"
    print(json.dumps({"status": status, "grades": totals}, ensure_ascii=False))
    return 2 if conflict else 0


if __name__ == "__main__":
    raise SystemExit(main())
