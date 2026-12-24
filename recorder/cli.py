"""Local command-line entry point; all data stays in the user directory."""
import argparse
import contextlib
import fcntl
import json
import os
import tempfile
import sqlite3
from . import storage
from .index import time_zone, set_time_zone
from pathlib import Path
from .index import DB, ROOT, connect, migrate, now, search, timestamp, validate_pages, upsert, stamp
from .browser import fetch_pages, fetch_recording, fetch_header
from .media import evidence, header_evidence, cut, transcript_tokens, store_tokens, select_tokens


@contextlib.contextmanager
def opened(path=DB):
    os.umask(0o077)
    with contextlib.closing(connect(path)) as db:
        migrate(db)
        yield db


@contextlib.contextmanager
def writer(path):
    path = storage.database(path)
    with os.fdopen(os.open(str(path)+'.lock',os.O_CREAT|os.O_WRONLY|os.O_NOFOLLOW,0o600),'a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        yield


def sync(db, mode='auto'):
    if mode=='auto':
        last=db.execute("SELECT 1 FROM sync_runs WHERE mode='full' AND status='ok' AND julianday(finished_at_utc)>julianday('now','-1 day') LIMIT 1").fetchone()
        mode='incremental' if last else 'full'
    known={r[0] for r in db.execute('SELECT recording_id FROM recordings')}
    with db:
        run=db.execute('INSERT INTO sync_runs(started_at_utc,mode,status) VALUES (?,?,?)',(now(),mode,'running')).lastrowid
        db.execute("UPDATE sync_runs SET status='interrupted',finished_at_utc=? WHERE status='running' AND run_id<>?",(now(),run))
    try:
        pages=fetch_pages(full=mode=='full')
        rows=validate_pages(pages,mode=='full')
        if mode=='incremental' and not all(item[0] in known for item in pages[-1]['items']):
            pages=fetch_pages(full=True)
            rows=validate_pages(pages,True)
            mode='full'
        if known and not known.intersection(row[0] for row in rows):
            raise ValueError('Account o elenco inatteso; indice preservato')
        with db:
            upsert(db,rows)
            db.execute("UPDATE sync_runs SET finished_at_utc=?, status='ok',mode=?,pages=?,records=? WHERE run_id=?",(now(),mode,len(pages),len(rows),run))
        result={'mode':mode,'pages':len(pages),'seen':len(rows),'total':db.execute('SELECT count(*) FROM recordings').fetchone()[0]}
        checked=0
        for row in db.execute('SELECT * FROM recordings WHERE header_pending=1 ORDER BY started_at_epoch_ns LIMIT 10').fetchall():
            try:
                header_evidence(db,row,fetch_header(row['url'],row['recording_id']))
                checked+=1
            except (RuntimeError,ValueError):
                break
        result['headers_checked']=checked
        result['headers_pending']=db.execute('SELECT count(*) FROM recordings WHERE header_pending=1').fetchone()[0]
        return result
    except Exception:
        with db:
            db.execute("UPDATE sync_runs SET finished_at_utc=?, status='failed',detail='Elenco non verificato' WHERE run_id=?",(now(),run))
        raise


def save_manifest(out, report):
    temp=out/'.manifest.tmp'
    temp.write_text(json.dumps(report,ensure_ascii=False,indent=2))
    temp.replace(out/'manifest.json')


def extract(db,a,b,out,track=0,exact=False,cache=None):
    storage.directory(ROOT)
    report=search(db,a,b); out=storage.directory(out, new=True)
    report['exports']=[]
    for n,row in enumerate(report['recordings'],1):
        entry={'recording_id':row['recording_id'],'status':'in_progress'}
        report['exports'].append(entry)
        save_manifest(out,report)
        try:
            with tempfile.TemporaryDirectory(prefix='recorder-',dir=ROOT) as temp:
                source=Path(temp)/'original.m4a'
                raw=fetch_recording(row['url'],row['recording_id'],source)
                state,tracks=evidence(db,row,source)
                entry['status']=state; entry['tracks']=tracks
                row['temporal_status']=state
                if cache is not None:
                    import shutil
                    cache = storage.directory(cache)
                    target=storage.private(cache/(row['recording_id']+'.m4a'))
                    if not target.exists(): shutil.copyfile(source,target)
                try:
                    tokens=transcript_tokens(raw,row['duration_ns'])
                    store_tokens(db,row['recording_id'],tokens)
                except ValueError:
                    tokens=None
                    entry['transcript_status']='unrecognized_format'
                if state!='compatible' or row['candidate_only']:
                    entry['detail']='Posizione temporale non verificabile: estrazione sospesa.'
                    continue
                if not 0<=track<len(tracks): raise ValueError('Traccia audio non disponibile')
                lo=max(a,row['started_at_epoch_ns'])-row['started_at_epoch_ns']; hi=min(b,row['ended_at_estimated_epoch_ns'])-row['started_at_epoch_ns']
                dest=out/f'{n:03d}.m4a'
                try: actual=cut(source,dest,lo,hi,tracks[track]['index'],exact)
                except ValueError:
                    if exact: raise
                    dest.unlink(missing_ok=True)
                    actual=cut(source,dest,lo,hi,tracks[track]['index'],True)
                entry.update(audio=dest.name,duration_ns=actual,estimated_start=stamp(row['started_at_epoch_ns']+lo),estimated_end=stamp(row['started_at_epoch_ns']+hi))
                if tokens is not None:
                    selected=select_tokens(tokens,lo,hi)
                    textpath=out/f'{n:03d}.json'
                    textpath.write_text(json.dumps({'tokens':selected,'untimed_tokens_omitted':sum(v[1] is None for v in tokens),'relative_to_original':True},ensure_ascii=False,indent=2))
                    (out/f'{n:03d}.txt').write_text(' '.join(t['text'] for t in selected))
                    entry['transcript']=textpath.name
                    entry['transcript_status']='available' if selected else 'no_timed_text_in_interval'
                else: entry.setdefault('transcript_status','unavailable')
        except Exception as error:
            entry['status']='failed'; entry['detail']=type(error).__name__
            (out/f'{n:03d}.m4a').unlink(missing_ok=True)
        finally:
            save_manifest(out,report)
    save_manifest(out,report)
    return report


def main(argv=None):
    parser=argparse.ArgumentParser(description='Google Recorder (Fedora)')
    parser.add_argument('--db',type=Path,default=DB)
    commands=parser.add_subparsers(dest='command',required=True)
    sync_parser=commands.add_parser('sync'); sync_parser.add_argument('--full',action='store_true'); commands.add_parser('status'); commands.add_parser('gui')
    commands.add_parser('set-timezone').add_argument('zone')
    for name in ('search','extract'):
        sub=commands.add_parser(name); sub.add_argument('start'); sub.add_argument('end')
        if name=='extract':
            sub.add_argument('--output',type=Path,required=True); sub.add_argument('--track',type=int,default=0); sub.add_argument('--exact',action='store_true'); sub.add_argument('--cache',type=Path)
    args=parser.parse_args(argv)
    if args.command=='gui':
        from .gui import launch
        launch(args.db); return 0
    try:
        with writer(args.db), opened(args.db) as db:
            if args.command=='sync': result=sync(db,'full' if args.full else 'auto')
            elif args.command=='set-timezone': result=set_time_zone(db,args.zone)
            elif args.command=='status':
                result={'count':db.execute('SELECT count(*) FROM recordings').fetchone()[0], 'headers_pending':db.execute('SELECT count(*) FROM recordings WHERE header_pending=1').fetchone()[0], 'states':[dict(r) for r in db.execute('SELECT temporal_status,count(*) AS count FROM recording_index GROUP BY temporal_status')], 'last_sync':[dict(r) for r in db.execute('SELECT * FROM sync_runs ORDER BY run_id DESC LIMIT 1')]}
            elif args.command=='search': result=search(db,timestamp(args.start,time_zone(db)),timestamp(args.end,time_zone(db)))
            else: result=extract(db,timestamp(args.start,time_zone(db)),timestamp(args.end,time_zone(db)),args.output,args.track,args.exact,args.cache)
        print(json.dumps(result,ensure_ascii=False,indent=2))
        if args.command=='extract' and (not result['exports'] or any('audio' not in x for x in result['exports'])): return 2
        return 0
    except (RuntimeError, ValueError, OSError, sqlite3.Error) as exc:
        print(f'Recorder: operazione interrotta ({type(exc).__name__})',file=__import__('sys').stderr); return 1

if __name__=='__main__': raise SystemExit(main())
