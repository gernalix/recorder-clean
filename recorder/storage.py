"""Unix storage guards for the recorder-owned database, backups and exports."""
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import stat
import tempfile


def external(path):
    path = Path(path).expanduser().absolute()
    for part in (path, *path.parents):
        if (part.name in {'.git', '..'} or part.is_symlink() or os.path.lexists(part / '.git')
                or ((part / 'HEAD').exists() and (part / 'objects').is_dir())):
            raise ValueError('Scegli una destinazione privata fuori da Git.')
    return path


def directory(path, *, new=False):
    path = external(path)
    if path == path.parent or path == Path.home():
        raise ValueError('Seleziona una cartella dedicata.')
    path.mkdir(mode=0o700, parents=True, exist_ok=not new)
    info = path.lstat()
    if (info.st_uid != os.getuid() or not stat.S_ISDIR(info.st_mode)
            or stat.S_IMODE(info.st_mode) != 0o700):
        raise PermissionError('Serve una cartella privata 0700.')
    return path


def private(path):
    path = external(path)
    if os.path.lexists(path):
        info = path.lstat()
        if (info.st_uid != os.getuid() or not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o600):
            raise PermissionError('Serve un file privato 0600.')
    return path


def database(path):
    path = external(path)
    directory(path.parent)
    for suffix in ('', '-wal', '-shm', '-journal', '.lock'):
        private(str(path) + suffix)
    return path


def verify(db):
    if (db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok'
            or db.execute('PRAGMA foreign_key_check').fetchone() is not None):
        raise ValueError('Verifica SQLite fallita.')


def backup(db):
    """Call after BEGIN IMMEDIATE and before changing schema or data."""
    if not db.in_transaction:
        raise ValueError('Serve il lock di scrittura.')
    source = database(Path(db.execute('PRAGMA database_list').fetchone()[2]))
    folder = directory(source.parent / 'backups')
    fd, filename = tempfile.mkstemp(prefix='before-migration-', suffix='.sqlite3', dir=folder)
    os.close(fd)
    destination = private(filename)
    with closing(sqlite3.connect(source.as_uri() + '?mode=ro', uri=True)) as reader:
        with closing(sqlite3.connect(destination)) as copy:
            reader.backup(copy)
        with closing(sqlite3.connect(destination.as_uri() + '?mode=ro', uri=True)) as check:
            verify(check)
            if (reader.execute('PRAGMA user_version').fetchone() != check.execute('PRAGMA user_version').fetchone()
                    or list(reader.iterdump()) != list(check.iterdump())):
                raise ValueError('Copia non verificata.')
    return destination
