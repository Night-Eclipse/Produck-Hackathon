"""Atomic provider-attempt allowance shared by local ProofSearch processes.

Only UTC day and attempted-call count are stored. No queries or credentials.
An attempt is reserved before transmission and is never refunded.
"""
import datetime
from contextlib import closing
import os
import sqlite3
from pathlib import Path


def reserve():
    """Reserve one attempt, returning False on exhaustion or invalid state."""
    try:
        raw_limit = os.environ.get('PROOFSEARCH_DAILY_CALL_LIMIT', '100')
        if not raw_limit.isascii() or not raw_limit.isdecimal():
            return False
        limit = int(raw_limit)
        if not 0 <= limit <= 1000000:
            return False
        if limit == 0:
            return False
        default = Path.home() / '.local' / 'state' / 'proofsearch' / 'provider-calls.sqlite3'
        path = Path(os.environ.get('PROOFSEARCH_BUDGET_DB', str(default))).expanduser()
        if not path.is_absolute() or str(path) == ':memory:':
            return False
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            pass
        else:
            os.close(fd)
        day = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
        with closing(sqlite3.connect(path, timeout=2)) as db, db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('CREATE TABLE IF NOT EXISTS calls (day TEXT PRIMARY KEY, attempts INTEGER NOT NULL)')
            row = db.execute('SELECT attempts FROM calls WHERE day = ?', (day,)).fetchone()
            count = row[0] if row else 0
            if type(count) is not int or not 0 <= count < limit:
                return False
            db.execute('INSERT INTO calls VALUES (?, 1) ON CONFLICT(day) DO UPDATE SET attempts = attempts + 1', (day,))
            db.execute('DELETE FROM calls WHERE day < ?', (day,))
        return True
    except (OSError, sqlite3.Error, ValueError, OverflowError):
        return False
