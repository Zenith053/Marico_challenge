"""The same queries on SQLite or MySQL (decision 13).

SQLite, one file, is the default: the demo and the tests need no server. MySQL is for many calls
at once: it locks only the rows a call changes, so calls to different shops never wait for each
other. Put MARICO_DATABASE=mysql://user:password@host:port/name in .env to use it
(experiments/mysql_local.sh starts one on this computer).

Write queries for SQLite, with ? for values. Where MySQL needs other words, use `pick`.
"""

import sqlite3
import threading
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import TypeVar
from urllib.parse import unquote, urlsplit

try:
    import pymysql
    from pymysql.constants import CLIENT
except ImportError:  # only needed for MySQL
    pymysql = None

ERRORS: tuple[type[Exception], ...] = (sqlite3.Error, *((pymysql.Error,) if pymysql else ()))
WAIT_SECONDS = 30  # for a lock that another call holds, before giving up
prepared: set[str] = set()  # databases whose tables this program has already made or checked
_DEADLOCK = 1213
T = TypeVar("T")


def is_mysql(where: str | Path) -> bool:
    return str(where).startswith("mysql://")


class Row:
    """A MySQL row that works like sqlite3.Row: row["sku"], row[0] and tuple(row)."""

    __slots__ = ("_names", "_values")

    def __init__(self, names: dict[str, int], values: tuple):
        self._names, self._values = names, values

    def __getitem__(self, key: str | int):
        return self._values[key if isinstance(key, int) else self._names[key]]

    def keys(self) -> list[str]:
        return list(self._names)

    def __iter__(self) -> Iterator:
        return iter(self._values)

    def __len__(self) -> int:
        return len(self._values)

    def __repr__(self) -> str:
        return repr(dict(zip(self._names, self._values)))


class _Rows:
    """A MySQL cursor that works like a sqlite3 one."""

    def __init__(self, cursor):
        self._cursor = cursor
        self._names = {column[0]: n for n, column in enumerate(cursor.description or ())}
        self.rowcount, self.lastrowid = cursor.rowcount, cursor.lastrowid

    def fetchone(self) -> Row | None:
        values = self._cursor.fetchone()
        return None if values is None else Row(self._names, values)

    def fetchall(self) -> list[Row]:
        return [Row(self._names, values) for values in self._cursor.fetchall()]

    def __iter__(self) -> Iterator[Row]:
        return iter(self.fetchall())


class Database:
    def __init__(self, where: str | Path):
        self.mysql = is_mysql(where)
        # A call's turn and its hang-up may use one connection from two threads: one at a time.
        self._turn = threading.RLock()
        if self.mysql:
            if pymysql is None:
                raise sqlite3.OperationalError("MySQL needs PyMySQL: pip install -r requirements.txt")
            url = urlsplit(str(where))
            self._db = pymysql.connect(
                host=url.hostname or "127.0.0.1", port=url.port or 3306, user=unquote(url.username or ""),
                password=unquote(url.password or ""), database=url.path.lstrip("/"), charset="utf8mb4",
                autocommit=True, client_flag=CLIENT.FOUND_ROWS,  # rowcount counts rows found, as in SQLite
            )
            self.execute(f"SET SESSION innodb_lock_wait_timeout = {WAIT_SECONDS}")
            # Many short writes: lock the rows a call changes, not the gaps around them as well.
            self.execute("SET SESSION TRANSACTION ISOLATION LEVEL READ COMMITTED")
        else:
            # The call page may use one connection from several threads, but only one at a time.
            self._db = sqlite3.connect(where, isolation_level=None, check_same_thread=False, timeout=WAIT_SECONDS)
            self._db.row_factory = sqlite3.Row
            self._db.execute("PRAGMA foreign_keys = ON")
            self._db.execute("PRAGMA journal_mode = WAL")  # others can read while one call writes

    def pick(self, sqlite: str, mysql: str) -> str:
        return mysql if self.mysql else sqlite

    def execute(self, sql: str, values: Iterable = ()):
        with self._turn:
            if not self.mysql:
                return self._db.execute(sql, tuple(values))
            cursor = self._db.cursor()
            cursor.execute(sql.replace("?", "%s"), tuple(values) or None)
            return _Rows(cursor)

    def executemany(self, sql: str, rows: Iterable[Iterable]) -> None:
        rows = [tuple(row) for row in rows]
        if not rows:
            return
        with self._turn:
            if self.mysql:
                self._db.cursor().executemany(sql.replace("?", "%s"), rows)
            else:
                self._db.executemany(sql, rows)

    def script(self, sql: str) -> None:
        if self.mysql:
            for statement in sql.split(";"):
                if statement.strip():
                    self.execute(statement)
        else:
            self._db.executescript(sql)

    @contextmanager
    def transaction(self):
        """Save everything inside, or nothing if something fails. SQLite: other calls wait their
        turn. MySQL: only for the rows this one locks."""
        with self._turn:
            self._db.execute("BEGIN IMMEDIATE") if not self.mysql else self._db.begin()
            try:
                yield
            except BaseException:
                self._db.rollback() if self.mysql else self._db.execute("ROLLBACK")
                raise
            self._db.commit() if self.mysql else self._db.execute("COMMIT")

    def again_if_deadlocked(self, work: Callable[[], T], tries: int = 3) -> T:
        """MySQL may stop one of two calls that wait for each other's rows. Then try again."""
        for attempt in range(tries):
            try:
                return work()
            except ERRORS as error:
                if not (self.mysql and error.args and error.args[0] == _DEADLOCK) or attempt == tries - 1:
                    raise
        raise AssertionError("not reached")

    def close(self) -> None:
        with suppress(*ERRORS):
            self._db.close()


def wipe(where: str | Path, tables: Iterable[str]) -> None:
    """Delete everything saved. `tables` are dropped in reverse, so that nothing points at a dropped one."""
    prepared.discard(str(where))
    if not is_mysql(where):
        for path in (Path(where), Path(f"{where}-wal"), Path(f"{where}-shm")):
            path.unlink(missing_ok=True)
        return
    database = Database(where)
    try:
        for table in reversed(list(tables)):
            database.execute(f"DROP TABLE IF EXISTS {table}")
    finally:
        database.close()
