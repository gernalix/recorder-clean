"""Private SQLite index and absolute/relative time calculations."""
import datetime as dt
import re
import sqlite3
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from . import storage

NS = 1_000_000_000
ROOT = Path.home() / '.local/share/recorder'
DB = ROOT / 'recordings-proof.sqlite3'
UUID = re.compile(r'[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}', re.I)


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def stamp(ns):
    seconds, fraction = divmod(ns, NS)
    return dt.datetime.fromtimestamp(seconds, dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%S') + f'.{fraction:09d}Z'


def time_zone(db=None):
    if db is not None:
        row = db.execute("SELECT zone FROM local_settings WHERE singleton=1").fetchone()
        if row:
            return ZoneInfo(row[0])
    try:
        with Path('/etc/localtime').open('rb') as current:
            return ZoneInfo.from_file(current, key='locale')
    except (OSError, ValueError):
        return ZoneInfo('UTC')


def set_time_zone(db, key):
    try:
        ZoneInfo(key)
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError('Fuso orario IANA sconosciuto.') from None
    with db:
        db.execute("""INSERT INTO local_settings VALUES (1,?)
                      ON CONFLICT(singleton) DO UPDATE SET zone=excluded.zone""", (key,))
    return {'configured': True}


def timestamp(text, zone=None):
    """Reject ambiguous/nonexistent naive local times. Explicit offsets resolve folds."""
    match = re.fullmatch(r'(.+?)(?:\.(\d{1,9}))?(Z|[+-]\d{2}:\d{2})?', text.strip())
    if not match:
        raise ValueError('Data non valida')
    base, fraction, offset = match.groups()
    value = dt.datetime.fromisoformat(base + (offset or ''))
    if value.tzinfo is None:
        zone = zone or time_zone()
        options = {value.replace(tzinfo=zone, fold=f).astimezone(dt.timezone.utc) for f in (0, 1)}
        options = [v for v in options if v.astimezone(zone).replace(tzinfo=None) == value]
        if len(options) != 1:
            raise ValueError('Ora ambigua o inesistente: specificare offset UTC (+01:00/+02:00)')
        value = options[0]
    delta = value.astimezone(dt.timezone.utc) - dt.datetime(1970, 1, 1, tzinfo=dt.timezone.utc)
    return (delta.days * 86400 + delta.seconds) * NS + delta.microseconds * 1000 + int((fraction or '').ljust(9, '0'))


def connect(path=DB):
    path = storage.database(path)
    if not path.exists():
        path.touch(mode=0o600, exist_ok=False)
    db = sqlite3.connect(path, timeout=30)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA foreign_keys=ON')
    db.execute('PRAGMA journal_mode=WAL')
    return db


def migrate(db):
    version = db.execute('PRAGMA user_version').fetchone()[0]
    if version == 3:
        db.execute('SELECT zone FROM local_settings LIMIT 0')
        return
    if version > 3:
        raise ValueError('Database di versione più recente')
    with db:
        db.execute('BEGIN IMMEDIATE')
        if db.execute("SELECT 1 FROM sqlite_schema WHERE type='table'").fetchone():
            storage.backup(db)
        db.execute('''CREATE TABLE IF NOT EXISTS recordings (
            recording_id TEXT PRIMARY KEY NOT NULL, title TEXT NOT NULL,
            started_at_utc TEXT NOT NULL, started_at_epoch_ns INTEGER NOT NULL,
            duration_ns INTEGER NOT NULL CHECK(duration_ns>=0), ended_at_estimated_utc TEXT NOT NULL,
            ended_at_estimated_epoch_ns INTEGER NOT NULL CHECK(ended_at_estimated_epoch_ns=started_at_epoch_ns+duration_ns),
            url TEXT NOT NULL, last_synced_at_utc TEXT NOT NULL)''')
        db.execute('CREATE INDEX IF NOT EXISTS recordings_start_end ON recordings(started_at_epoch_ns, ended_at_estimated_epoch_ns)')
        db.execute('''CREATE TABLE IF NOT EXISTS media_evidence (
            recording_id TEXT PRIMARY KEY REFERENCES recordings(recording_id),
            source_duration_ns INTEGER NOT NULL, creation_epoch_ns INTEGER,
            media_duration_ns INTEGER NOT NULL, delta_ns INTEGER,
            temporal_status TEXT NOT NULL CHECK(temporal_status IN ('compatible','possible_discontinuity','unverifiable')),
            tracks_json TEXT NOT NULL, verified_at_utc TEXT NOT NULL)''')
        db.execute('''CREATE TABLE IF NOT EXISTS sync_runs (
            run_id INTEGER PRIMARY KEY, started_at_utc TEXT NOT NULL, finished_at_utc TEXT,
            mode TEXT NOT NULL, status TEXT NOT NULL, pages INTEGER, records INTEGER, detail TEXT)''')
        db.execute('''CREATE TABLE IF NOT EXISTS transcript_tokens (
            recording_id TEXT NOT NULL REFERENCES recordings(recording_id), ordinal INTEGER NOT NULL,
            text TEXT NOT NULL, start_ms INTEGER, end_ms INTEGER, PRIMARY KEY(recording_id, ordinal))''')
        db.execute('''CREATE VIEW IF NOT EXISTS recording_index AS SELECT r.*, m.creation_epoch_ns,
            m.delta_ns, COALESCE(m.temporal_status,'unverifiable') AS temporal_status,
            m.media_duration_ns,m.tracks_json,m.verified_at_utc
            FROM recordings r LEFT JOIN media_evidence m ON m.recording_id=r.recording_id''')
        if 'header_pending' not in {r[1] for r in db.execute('PRAGMA table_info(recordings)')}:
            db.execute('ALTER TABLE recordings ADD COLUMN header_pending INTEGER NOT NULL DEFAULT 0 CHECK(header_pending IN (0,1))')
        if 'method' not in {r[1] for r in db.execute('PRAGMA table_info(media_evidence)')}:
            db.execute("ALTER TABLE media_evidence ADD COLUMN method TEXT NOT NULL DEFAULT 'ffprobe'")
            db.execute('DROP VIEW recording_index')
            db.execute('''CREATE VIEW recording_index AS SELECT r.*, m.creation_epoch_ns, m.delta_ns,
                COALESCE(m.temporal_status,'unverifiable') AS temporal_status, m.media_duration_ns,m.tracks_json,m.verified_at_utc,m.method
                FROM recordings r LEFT JOIN media_evidence m ON m.recording_id=r.recording_id''')
        db.execute('''CREATE TABLE IF NOT EXISTS local_settings (
            singleton INTEGER PRIMARY KEY CHECK(singleton=1), zone TEXT NOT NULL)''')
        db.execute('PRAGMA user_version=3')
        storage.verify(db)


def protobuf_ns(value):
    seconds = int(value[0]); nanos = int(value[1] or 0) if len(value)>1 else 0
    if not 0 <= nanos < NS or seconds < 0:
        raise ValueError('Timestamp protobuf non valido')
    return seconds * NS + nanos


def validate_pages(pages, full):
    if not pages:
        raise ValueError('Nessuna pagina autenticata')
    rows = {}; prior = None
    for page in pages:
        items = page['items']; cursor = protobuf_ns(page['cursor']); size = int(page['size'])
        if page['more'] not in (0,1,False,True,None) or not 0 < size <= 1000 or len(items) > size or (prior is not None and abs(cursor-prior)>1_000_000):
            raise ValueError('Paginazione incoerente')
        times = []
        for item in items:
            rid, title, start, duration, sid = item
            if not UUID.fullmatch(rid) or not UUID.fullmatch(sid) or not isinstance(title, str):
                raise ValueError('Metadati non validi')
            start, duration = protobuf_ns(start), protobuf_ns(duration)
            if not start or start + duration >= 2**63:
                raise ValueError('Intervallo non valido')
            row = (rid, title, stamp(start), start, duration, stamp(start+duration), start+duration, 'https://recorder.google.com/'+sid)
            if rid in rows and rows[rid] != row:
                raise ValueError('Duplicato con metadati differenti')
            rows[rid] = row; times.append(start)
        if times != sorted(times, reverse=True) or (times and (times[-1] >= cursor or times[0] > cursor + 1_000_000)):
            raise ValueError('Cursore non avanzato')
        if times:
            prior = times[-1]
        elif page is not pages[-1]:
            raise ValueError('Pagina vuota intermedia')
    if full and len(pages[-1]['items']) >= pages[-1]['size'] and pages[-1]['more']:
        raise ValueError('Elenco incompleto')
    return list(rows.values())


def upsert(db, rows):
    has_history=bool(db.execute('SELECT 1 FROM recordings LIMIT 1').fetchone())
    with db:
        for row in rows:
            previous = db.execute('SELECT started_at_epoch_ns,duration_ns,url FROM recordings WHERE recording_id=?', (row[0],)).fetchone()
            revised=previous is not None and tuple(previous) != (row[3], row[4], row[7])
            if revised:
                db.execute('DELETE FROM media_evidence WHERE recording_id=?', (row[0],))
                db.execute('DELETE FROM transcript_tokens WHERE recording_id=?', (row[0],))
            db.execute('''INSERT INTO recordings (recording_id,title,started_at_utc,started_at_epoch_ns,duration_ns,ended_at_estimated_utc,ended_at_estimated_epoch_ns,url,last_synced_at_utc,header_pending)
                VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT(recording_id) DO UPDATE SET
                title=excluded.title,started_at_utc=excluded.started_at_utc,started_at_epoch_ns=excluded.started_at_epoch_ns,
                duration_ns=excluded.duration_ns,ended_at_estimated_utc=excluded.ended_at_estimated_utc,
                ended_at_estimated_epoch_ns=excluded.ended_at_estimated_epoch_ns,url=excluded.url,last_synced_at_utc=excluded.last_synced_at_utc,header_pending=MAX(recordings.header_pending,excluded.header_pending)''', (*row,now(),int(revised or (has_history and previous is None))))


def search(db, a, b):
    if a >= b:
        raise ValueError('La fine deve seguire l’inizio')
    rows = [dict(r) for r in db.execute('''SELECT * FROM recording_index WHERE started_at_epoch_ns < ? AND
        MAX(ended_at_estimated_epoch_ns, COALESCE(creation_epoch_ns,0)) > ? ORDER BY started_at_epoch_ns''', (b,a))]
    cursor = a; gaps = []; overlaps = []
    for r in rows:
        start = max(a,r['started_at_epoch_ns']); end = min(b,r['ended_at_estimated_epoch_ns'])
        r['candidate_only'] = end <= start
        if r['candidate_only']:
            continue
        if start > cursor: gaps.append([stamp(cursor),stamp(start)])
        if start < cursor: overlaps.append([stamp(start),stamp(min(end,cursor))])
        cursor = max(cursor,end)
    if cursor < b: gaps.append([stamp(cursor),stamp(b)])
    return {'recordings':rows,'estimated_gaps':gaps,'estimated_overlaps':overlaps,
            'note':'Copertura stimata: pause o fine sconosciuta possono cambiare gli intervalli; le registrazioni precedenti non verificate possono estendersi oltre la fine stimata.'}
