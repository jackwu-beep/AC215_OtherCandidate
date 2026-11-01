"""DB-API boundary for SQLite and PostgreSQL, with short per-case locks.

The domain repository owns SQL and transactions. This adapter preserves its
qmark parameters and JSON text interface; PostgreSQL stores payloads as JSONB.
"""
from contextlib import contextmanager
import hashlib
import json
import re
import sqlite3
import time


def lock_key(namespace, identity):
    raw = hashlib.sha256((namespace + ':' + identity).encode()).digest()[:8]
    return int.from_bytes(raw, 'big', signed=True)


def postgres_sql(query):
    """Translate placeholders only outside quoted SQL literals/identifiers."""
    pieces, quoted, index = [], None, 0
    while index < len(query):
        char = query[index]
        if quoted:
            pieces.append(char)
            if char == quoted:
                if index + 1 < len(query) and query[index + 1] == quoted:
                    pieces.append(query[index + 1])
                    index += 1
                else:
                    quoted = None
        elif char in "'\"":
            quoted = char
            pieces.append(char)
        elif char.isalpha() or char == '_':
            end = index + 1
            while end < len(query) and (query[end].isalnum() or query[end] == '_'):
                end += 1
            word = query[index:end]
            pieces.append('_ibb_order' if word.lower() == 'rowid' else word)
            index = end - 1
        else:
            pieces.append('%s' if char == '?' else char)
        index += 1
    return ''.join(pieces)


class Cursor:
    def __init__(self, cursor):
        self.cursor = cursor

    @property
    def rowcount(self):
        return self.cursor.rowcount

    def _row(self, row):
        if row is None:
            return None
        return tuple(json.dumps(value) if column[1] in (114, 3802) else value
                     for value, column in zip(row, self.cursor.description))

    def fetchone(self):
        return self._row(self.cursor.fetchone())

    def fetchall(self):
        return [self._row(row) for row in self.cursor.fetchall()]

    def __iter__(self):
        return iter(self.fetchall())


class Connection:
    def __init__(self, raw, dialect):
        self.raw, self.dialect = raw, dialect

    def execute(self, query, parameters=()):
        if self.dialect == 'sqlite':
            return self.raw.execute(query, parameters)
        if query.strip().upper() in ('BEGIN IMMEDIATE', 'BEGIN'):
            # psycopg2 opens the transaction on the first statement.
            query = 'SELECT 1'
        cursor = self.raw.cursor()
        cursor.execute(postgres_sql(query), parameters or None)
        return Cursor(cursor)

    def executescript(self, script):
        if self.dialect == 'sqlite':
            return self.raw.executescript(script)
        for statement in script.split(';'):
            statement = statement.strip()
            if not statement:
                continue
            if re.match(r'CREATE TABLE IF NOT EXISTS\b', statement, re.I):
                statement = re.sub(r'\bpayload TEXT NOT NULL\b', 'payload JSONB NOT NULL', statement)
                # PostgreSQL REAL is float32; epoch-second leases require
                # float64 precision to avoid rounding a lease by minutes.
                statement = re.sub(r'\bREAL\b', 'DOUBLE PRECISION', statement)
                end = statement.rfind(')')
                statement = statement[:end] + ', _ibb_order BIGSERIAL UNIQUE' + statement[end:]
            self.execute(statement)

    def lock(self, namespace, identity, *, wait=True, shared=False):
        if self.dialect == 'sqlite':
            return True  # BEGIN IMMEDIATE already serializes SQLite writers.
        function = ('pg_advisory_xact_lock' if wait else 'pg_try_advisory_xact_lock') + ('_shared' if shared else '')
        result = self.execute('SELECT ' + function + '(?)', (lock_key(namespace, identity),)).fetchone()
        return True if wait else result[0]

    def lock_case(self, tracker_id, *, wait=True, shared=False):
        return self.lock('purchase-case', tracker_id, wait=wait, shared=shared)

    def lock_tables_for_migration(self, tables):
        if any(not re.fullmatch(r'[a-z_][a-z0-9_]*', table) for table in tables):
            raise ValueError('invalid_migration_table')
        if self.dialect == 'postgres':
            self.execute('LOCK TABLE ' + ','.join(tables) + ' IN SHARE ROW EXCLUSIVE MODE')

    def clock(self):
        return float(self.execute('SELECT EXTRACT(EPOCH FROM clock_timestamp())').fetchone()[0]) if self.dialect == 'postgres' else time.time()

    def for_update(self, query, *, skip_locked=False):
        return query + (' FOR UPDATE' + (' SKIP LOCKED' if skip_locked else '') if self.dialect == 'postgres' else '')


@contextmanager
def connection(path, database_url=None, *, connect_factory=None, schema='inspectbeforebuy', initialize=False):
    if database_url:
        if connect_factory is None:
            try:
                import psycopg2
            except ImportError as error:
                raise RuntimeError('PostgreSQL requires the pinned services/api/requirements-postgres.txt add-on') from error
            connect_factory = psycopg2.connect
        raw = connect_factory(database_url, connect_timeout=10)
        dialect = 'postgres'
    else:
        raw = sqlite3.connect(path, timeout=10)
        raw.execute('PRAGMA journal_mode=WAL')
        dialect = 'sqlite'
    try:
        with raw:
            if dialect == 'postgres':
                # Bound lock waits without logging a DSN or credentials.
                with raw.cursor() as cursor:
                    cursor.execute("SET LOCAL lock_timeout = '10s'")
                    cursor.execute("SET LOCAL statement_timeout = '30s'")
                    if not re.fullmatch(r'[a-z_][a-z0-9_]{0,62}', schema):
                        raise ValueError('invalid_database_schema')
                    if initialize:
                        cursor.execute('SELECT pg_advisory_xact_lock(%s)', (lock_key('schema-initialize', schema),))
                        cursor.execute('CREATE SCHEMA IF NOT EXISTS "' + schema + '"')
                    cursor.execute('SET LOCAL search_path TO "' + schema + '"')
            yield Connection(raw, dialect)
    finally:
        raw.close()
