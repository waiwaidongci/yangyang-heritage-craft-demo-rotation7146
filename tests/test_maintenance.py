import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from service import snapshot_report
from service.application import Application


class MaintenanceTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.live = Path(directory.name) / 'live.db'
        self.target = Path(directory.name) / 'standalone.db'
        Application(self.live, lambda db: db.execute('CREATE TABLE IF NOT EXISTS "odd""name"(k)'), {})

    def cli(self, *command):
        return subprocess.run([sys.executable, '-m', 'service', '--db', str(self.live), *map(str, command)],
                              check=False, capture_output=True, text=True, timeout=10)

    def test_cli_exports_then_checks_digest_and_escaped_table_name(self):
        result = self.cli('snapshot', self.target)
        self.assertEqual(result.returncode, 0, result.stderr)
        manifest = json.loads(result.stdout)
        self.assertEqual(manifest['table_rows']['odd"name'], 0)
        verified = self.cli('inspect-snapshot', self.target, '--sha256', manifest['sha256'])
        self.assertEqual(verified.returncode, 0, verified.stderr)
        self.assertEqual(json.loads(verified.stdout), manifest)

    def test_cli_digest_mismatch_is_structured_without_snapshot_contents(self):
        self.assertEqual(self.cli('snapshot', self.target).returncode, 0)
        result = self.cli('inspect-snapshot', self.target, '--sha256', '9' * 64)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(json.loads(result.stderr)['error']['code'], 'snapshot_unavailable')

    def test_inspector_rejects_live_sidecars(self):
        self.assertEqual(self.cli('snapshot', self.target).returncode, 0)
        Path(str(self.target) + '-wal').write_bytes(b'journal')
        with self.assertRaisesRegex(ValueError, 'standalone'):
            snapshot_report.inspect(self.target)

    def test_cli_refuses_to_create_backup_of_missing_database(self):
        self.live.unlink()
        result = self.cli('snapshot', self.target)
        self.assertEqual(result.returncode, 2)
        self.assertFalse(self.target.exists())
        self.assertFalse(self.live.exists())
