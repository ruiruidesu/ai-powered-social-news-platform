"""PostgreSQL access: a connection pool plus the named queries in queries.sql.

The SQL lives in one file that docs/design/validate_schema.py exercised
against a real database; Python only names and runs it. Every connection
sets search_path to the `news` schema. Each service connects with its own
login role (reviewer for the API, collector, orchestrator, ...), so the
database itself enforces which layer each process may write.
"""

import re
from collections.abc import Iterator
from contextlib import contextmanager
from functools import cache
from pathlib import Path
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

QUERY_FILE = Path(__file__).with_name("queries.sql")


class DatabaseError(RuntimeError):
    """A database rule refused the operation; the message is safe to show."""


class Conflict(DatabaseError):
    """The data is not in a state that allows this (illegal transition, duplicate, rule)."""


class NotFound(DatabaseError):
    pass


@cache
def queries() -> dict[str, str]:
    blocks = re.split(r"^-- name: (\w+)\s*$", QUERY_FILE.read_text(encoding="utf-8"), flags=re.M)
    return {blocks[i]: blocks[i + 1].strip().rstrip(";") for i in range(1, len(blocks), 2)}


def _configure(conn: psycopg.Connection) -> None:
    conn.execute("SET search_path = news, public")
    conn.commit()


def translate(exc: psycopg.Error) -> DatabaseError:
    """Turn a database refusal into an error the API can return as-is."""
    message = (exc.diag.message_primary if exc.diag else None) or str(exc).splitlines()[0]
    if isinstance(exc, (psycopg.errors.RaiseException, psycopg.errors.UniqueViolation,
                        psycopg.errors.CheckViolation, psycopg.errors.ForeignKeyViolation)):
        return Conflict(message)
    if isinstance(exc, psycopg.errors.InsufficientPrivilege):
        return Conflict(f"Not allowed for this service's role: {message}")
    return DatabaseError(message)


class Session:
    """One connection inside one transaction."""

    def __init__(self, conn: psycopg.Connection) -> None:
        self.conn = conn

    def all(self, name: str, **params: Any) -> list[dict[str, Any]]:
        with self.conn.cursor(row_factory=dict_row) as cur:
            cur.execute(queries()[name], params)
            return cur.fetchall() if cur.description else []

    def one(self, name: str, **params: Any) -> dict[str, Any] | None:
        rows = self.all(name, **params)
        return rows[0] if rows else None

    def sql(self, statement: str, **params: Any) -> list[dict[str, Any]]:
        with self.conn.cursor(row_factory=dict_row) as cur:
            cur.execute(statement, params)
            return cur.fetchall() if cur.description else []


class Database:
    def __init__(self, conninfo: str, *, min_size: int = 1, max_size: int = 5) -> None:
        self.pool = ConnectionPool(conninfo, min_size=min_size, max_size=max_size,
                                   configure=_configure, open=True)

    def close(self) -> None:
        self.pool.close()

    @contextmanager
    def session(self) -> Iterator[Session]:
        """A transaction: committed on success, rolled back on any error."""
        with self.pool.connection() as conn:
            try:
                with conn.transaction():
                    yield Session(conn)
            except psycopg.Error as exc:
                raise translate(exc) from None
