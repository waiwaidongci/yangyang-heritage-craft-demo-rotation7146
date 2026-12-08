"""Inspect a retained database with a bounded, metadata-only report."""
from contextlib import closing
from datetime import datetime, timezone
from hashlib import file_digest
from pathlib import Path
import sqlite3

from .snapshot import integrity


def quote_identifier(name):
    return '"' + name.replace('"', '""') + '"'


def inspect(path, *, expected_digest=None):
    source = Path(path).resolve(strict=True)
    if not source.is_file():
        raise ValueError('Snapshot must be a regular file')
    with source.open('rb') as stream:
        observed = file_digest(stream, 'sha256').hexdigest()
    if expected_digest is not None and observed != expected_digest.lower():
        raise ValueError('Snapshot SHA-256 differs from the expected digest')
    # A published snapshot is standalone and never shares a live journal.
    for suffix in ('-wal', '-journal'):
        if Path(str(source) + suffix).exists():
            raise ValueError('A snapshot must be a standalone SQLite file')
    with closing(sqlite3.connect(source.as_uri() + '?mode=ro&immutable=1', uri=True)) as db:
        if integrity(db) != ['ok']:
            raise ValueError('Snapshot failed SQLite validation')
        tables = db.execute('''SELECT name FROM sqlite_schema WHERE type='table'
            AND name NOT LIKE 'sqlite_%' ORDER BY name LIMIT 101''').fetchall()
        count = len(tables)
        if count > 100:
            raise ValueError('Snapshot schema has more than 100 application tables')
        table_sizes = {name: db.execute('SELECT count(*) FROM ' + quote_identifier(name)).fetchone()[0]
                       for (name,) in tables}
    stat = source.stat()
    modified = datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat()
    return {'name': source.name, 'sha256': observed, 'bytes': stat.st_size, 'modified_at': modified,
            'table_rows': table_sizes, 'valid': True}
