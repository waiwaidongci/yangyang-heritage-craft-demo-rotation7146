"""Create a consistent SQLite snapshot without copying a live WAL file."""
from contextlib import closing
from pathlib import Path
import os
import sqlite3
import tempfile


def read_only(path):
    absolute = Path(path).resolve(strict=True)
    if not absolute.is_file():
        raise ValueError('Database must be a regular file')
    return sqlite3.connect(absolute.as_uri() + '?mode=ro', uri=True, timeout=5)


def integrity(db):
    return [row[0] for row in db.execute('PRAGMA quick_check')]


def create(source, target):
    """Write a single durable file using an exclusive destination name."""
    source, target = Path(source), Path(target)
    target_parent = target.parent.resolve(strict=True)
    if target.exists() or target.is_symlink():
        raise FileExistsError(f'Snapshot already exists: {target.name}')
    work_file, name = tempfile.mkstemp(prefix='.snapshot-', suffix='.db', dir=target_parent)
    os.close(work_file)
    temporary = Path(name)
    try:
        with closing(read_only(source)) as live, closing(sqlite3.connect(temporary)) as copy:
            live.backup(copy, pages=128, sleep=0.05)
            journal, = copy.execute('PRAGMA journal_mode=DELETE').fetchone()
            if journal.lower() != 'delete' or integrity(copy) != ['ok']:
                raise ValueError('Snapshot failed SQLite validation')
        with temporary.open('rb') as stream:
            os.fsync(stream.fileno())
        # Link creation fails atomically if another operator publishes this name first.
        os.link(temporary, target)
        directory = os.open(target_parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        temporary.unlink(missing_ok=True)
        for suffix in ('-shm', '-wal', '-journal'):
            temporary.with_name(temporary.name + suffix).unlink(missing_ok=True)
    return target
