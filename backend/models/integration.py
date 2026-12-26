"""SQLite storage contract. JSON blobs deliberately have no ORM serializer."""

import re
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import text

DDL = Path(__file__).with_name("integration_v1.sql").read_text(encoding="utf-8")


def migrate(engine):
    if engine.dialect.name != "sqlite":
        raise RuntimeError("Integration v1 requires SQLite")
    with engine.connect() as conn:
        sql = conn.exec_driver_sql
        sql("PRAGMA foreign_keys=ON")
        if sql("PRAGMA foreign_keys").scalar() != 1:
            raise RuntimeError("foreign_keys is off")
        sql("BEGIN IMMEDIATE")
        count = 0
        try:
            for stmt in re.sub(r"--[^\n]*", "", DDL).split(";"):
                if not stmt.strip():
                    continue
                stmt = stmt.strip()
                kind, name = re.match(r"CREATE (TABLE|INDEX) IF NOT EXISTS (\w+)", stmt).groups()
                sql(stmt)
                actual = sql(
                    "SELECT sql FROM sqlite_master WHERE type=? AND name=?", (kind.lower(), name)
                ).scalar()
                expected = stmt.replace(" IF NOT EXISTS", "")
                if name == "integration_family_cleanup" and actual:
                    # Only the exact pre-state-machine schema is upgradable. Existing
                    # reservations stay pending, including those awaiting a retry.
                    previous, column = re.split(r",\s+(?=state TEXT )", expected[:-1], maxsplit=1)
                    if " ".join(actual.split()) == " ".join((previous + ")").split()):
                        sql("ALTER TABLE integration_family_cleanup ADD COLUMN " + column)
                        actual = sql(
                            "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (name,)
                        ).scalar()
                if not actual or " ".join(actual.split()) != " ".join(expected.split()):
                    raise RuntimeError(f"Incompatible integration schema: {name}")
                count += kind == "TABLE"
            if sql("PRAGMA foreign_key_check").first() is not None:
                raise RuntimeError("foreign_key_check failed")
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        if sql("PRAGMA integrity_check").scalars().all() != ["ok"]:
            raise RuntimeError("integrity_check failed")
        return {"tables": count, "foreign_key_check": [], "integrity_check": "ok"}


def execute(db, statement, **args):
    return db.execute(text(statement), args)


def one(db, statement, **args):
    return execute(db, statement, **args).mappings().one_or_none()


@contextmanager
def immediate(db):
    # All callers start with a clean Session, never commit the caller's work.
    if db.new or db.dirty or db.deleted:
        raise RuntimeError("Unexpected pending writes")
    db.expire_all()
    try:
        execute(db, "BEGIN IMMEDIATE")
        yield
        db.commit()
    except BaseException:
        db.rollback()
        raise
