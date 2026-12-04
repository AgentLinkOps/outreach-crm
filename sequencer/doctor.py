"""Offline checks for the runtime and selected local database."""
from contextlib import closing
import sqlite3
import sys

from . import __version__
from .store import SCHEMA, Refused, Store


def inspect(path):
    result = {"version": __version__, "python": sys.version.split()[0], "sqlite": sqlite3.sqlite_version,
              "database": str(path.absolute()), "expected_schema": SCHEMA, "state": "ready"}
    with closing(sqlite3.connect(":memory:")) as probe:
        try:
            json_ok = probe.execute("SELECT json_valid('[]')").fetchone()[0] == 1
        except sqlite3.DatabaseError:
            json_ok = False
    if sys.version_info < (3, 10) or sqlite3.sqlite_version_info < (3, 38) or not json_ok:
        return result | {"state": "hold", "next": "Use Python 3.10+ with SQLite 3.38+ and JSON support."}
    if not path.exists() and not path.is_symlink():
        return result | {"workspace": "missing", "next": "Run setup for your project and sender."}
    try:
        with Store(path, initializing=True, readonly=True) as store:
            version = store.version
            tables = {r[0] for r in store.db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
            required = {"workspace", "projects", "mailboxes", "campaigns", "queue", "enrollments", "attempts"}
            if not required <= tables or (version == SCHEMA and "project_mailboxes" not in tables):
                return result | {"state": "hold", "workspace": "unrecognized"}
            identity = store.db.execute("SELECT id FROM workspace WHERE singleton=1").fetchone()
            if not identity or not identity[0]:
                return result | {"state": "hold", "workspace": "unrecognized"}
    except (Refused, OSError, sqlite3.Error) as error:
        return result | {"state": "hold", "workspace": "unreadable",
                         "next": str(error) if isinstance(error, Refused) else "Check the database file and permissions."}
    if version != SCHEMA:
        next_step = ("Back up with the previous release and upgrade an offline copy."
                     if 1 <= version < SCHEMA else "Use a release compatible with this schema.")
        return result | {"state": "hold", "workspace": "schema_mismatch", "schema": version, "next": next_step}
    return result | {"workspace": "configured", "schema": version, "next": "Run preview for your project."}
