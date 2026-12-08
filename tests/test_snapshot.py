from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from service import snapshot
from service.application import Application


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.live = self.root / 'live.db'
        self.target = self.root / 'saved.db'
        self.app = Application(self.live, lambda db: db.execute('CREATE TABLE IF NOT EXISTS t(k)'), {})

    def test_wal_snapshot_includes_commits_without_uncommitted_rows(self):
        with self.app.storage.connection() as db:
            db.execute('INSERT INTO t VALUES(1)')
            db.execute('BEGIN IMMEDIATE')
            db.execute('INSERT INTO t VALUES(2)')
            snapshot.create(self.live, self.target)
            db.rollback()
        with closing(sqlite3.connect(self.target)) as checked:
            self.assertEqual(checked.execute('SELECT k FROM t').fetchall(), [(1,)])
        self.assertFalse(Path(str(self.target) + '-wal').exists())

    def test_parallel_publication_retains_single_consistent_backup(self):
        def attempt(_):
            try:
                return snapshot.create(self.live, self.target)
            except FileExistsError:
                return None
        with ThreadPoolExecutor(2) as pool:
            self.assertCountEqual(list(pool.map(attempt, (0, 1))), [self.target, None])
        self.assertEqual(list(self.root.glob('.snapshot-*')), [])

    def test_failed_read_does_not_publish_or_leave_temporary_files(self):
        with self.assertRaises(FileNotFoundError):
            snapshot.create(self.root / 'missing.db', self.target)
        self.assertFalse(self.target.exists())
        self.assertEqual(list(self.root.glob('.snapshot-*')), [])
