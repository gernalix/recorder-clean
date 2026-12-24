from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from recorder.index import connect, migrate, set_time_zone, time_zone, timestamp
from recorder.storage import directory


class StorageTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / 'index.sqlite3'

    def test_existing_database_backup_and_private_zone(self):
        with closing(connect(self.path)) as db:
            db.executescript('PRAGMA user_version=2; CREATE TABLE old(i); INSERT INTO old VALUES(7);')
            migrate(db)
            set_time_zone(db, 'UTC')
            self.assertEqual(timestamp('2020-02-01T00:00:00', time_zone(db)),
                             timestamp('2020-02-01T00:00:00+00:00'))
            with self.assertRaises(ValueError):
                set_time_zone(db, 'invalid/zone')
            self.assertEqual(time_zone(db).key, 'UTC')
            self.assertEqual(db.execute('SELECT i FROM old').fetchone()[0], 7)
            migrate(db)
        backup, = list((self.root / 'backups').glob('*.sqlite3'))
        self.assertEqual(backup.stat().st_mode & 0o777, 0o600)
        self.assertEqual(backup.parent.stat().st_mode & 0o777, 0o700)
        with closing(sqlite3.connect(backup)) as before:
            self.assertEqual(before.execute('PRAGMA user_version').fetchone()[0], 2)
            self.assertEqual(before.execute('SELECT i FROM old').fetchone()[0], 7)

    def test_backup_failure_precedes_changes(self):
        with closing(connect(self.path)) as db:
            db.execute('CREATE TABLE old(i)')
            with patch('recorder.storage.backup', side_effect=OSError), self.assertRaises(OSError):
                migrate(db)
            self.assertFalse(db.in_transaction)
            self.assertFalse(db.execute("SELECT name FROM sqlite_schema WHERE name='local_settings'").fetchall())

    def test_guard_private_output_and_sidecars(self):
        (self.root / 'link').symlink_to(self.root)
        with self.assertRaises(ValueError):
            directory(self.root / 'link/output')
        Path(str(self.path) + '-wal').symlink_to(self.root / 'absent')
        with self.assertRaises(ValueError):
            connect(self.path)
        (self.root / '.git').mkdir()
        with self.assertRaises(ValueError):
            directory(self.root / 'exports')
