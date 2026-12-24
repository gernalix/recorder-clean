"""Probe original audio and extract verified intervals with FFmpeg."""
import json
import subprocess
from decimal import Decimal
from .index import NS, now, timestamp


def probe(path):
    result = subprocess.run(['ffprobe','-v','error','-show_format','-show_streams','-of','json',str(path)],capture_output=True,check=True,text=True)
    return json.loads(result.stdout)


def evidence(db, row, path):
    media = probe(path)
    duration = int(Decimal(media['format']['duration'])*NS)
    value = media['format'].get('tags',{}).get('creation_time')
    creation = timestamp(value) if value else None
    tracks = [{'index':s['index'],'codec':s.get('codec_name'),'channels':s.get('channels'),'duration':s.get('duration')} for s in media['streams'] if s['codec_type']=='audio']
    if not tracks:
        raise ValueError('Nessuna traccia audio')
    state,delta=classify(row,creation,duration)
    with db:
        db.execute('''INSERT OR REPLACE INTO media_evidence (recording_id,source_duration_ns,creation_epoch_ns,media_duration_ns,delta_ns,temporal_status,tracks_json,verified_at_utc,method) VALUES (?,?,?,?,?,?,?,?,?)''', (row['recording_id'],row['duration_ns'],creation,duration,delta,state,json.dumps(tracks),now(),'ffprobe'))
        db.execute('UPDATE recordings SET header_pending=0 WHERE recording_id=?',(row['recording_id'],))
    return state,tracks


def classify(row,creation,duration):
    delta = creation-row['started_at_epoch_ns']-row['duration_ns'] if creation is not None else None
    # The container has second-resolution timestamps and possible save latency.
    # Match the original duration too; an edited or mismatched file is unverified.
    state='unverifiable'
    if delta is not None and abs(duration-row['duration_ns']) <= NS//4:
        if -NS <= delta <= 2*NS: state='compatible'
        elif delta>2*NS: state='possible_discontinuity'
    return state,delta


def header_evidence(db,row,header):
    if not header.get('available'):
        if header.get('status') in (401,403,429,500,502,503,504):
            raise RuntimeError('Header non disponibile temporaneamente')
        with db: db.execute('UPDATE recordings SET header_pending=0 WHERE recording_id=?',(row['recording_id'],))
        return None
    if not 0<header['bytes']<=4096 or header['scale']<=0: raise ValueError('Header M4A non valido')
    creation=(header['creation']-2082844800)*NS
    duration=header['duration']*NS//header['scale']
    state,delta=classify(row,creation,duration)
    with db:
        db.execute('''INSERT OR REPLACE INTO media_evidence (recording_id,source_duration_ns,creation_epoch_ns,media_duration_ns,delta_ns,temporal_status,tracks_json,verified_at_utc,method) VALUES (?,?,?,?,?,?,?,?,?)''',(row['recording_id'],row['duration_ns'],creation,duration,delta,state,'[]',now(),'range_mvhd'))
        db.execute('UPDATE recordings SET header_pending=0 WHERE recording_id=?',(row['recording_id'],))
    return state


def cut(source, dest, start_ns, end_ns, track, exact=False):
    if not 0 <= start_ns < end_ns:
        raise ValueError('Offset non validi')
    seconds=lambda n: str(Decimal(n)/NS)
    command=['ffmpeg','-nostdin','-v','error','-n','-ss',seconds(start_ns),'-i',str(source),'-t',seconds(end_ns-start_ns),'-map',f'0:{track}','-vn','-sn','-dn','-map_metadata','-1','-c:a','aac' if exact else 'copy']
    if exact: command+=['-b:a','192k']
    subprocess.run([*command,str(dest)],check=True,capture_output=True)
    actual=int(Decimal(probe(dest)['format']['duration'])*NS)
    tolerance=100_000_000 if exact else 150_000_000
    if abs(actual-(end_ns-start_ns))>tolerance:
        raise ValueError('Durata del ritaglio fuori tolleranza')
    subprocess.run(['ffmpeg','-nostdin','-v','error','-i',str(dest),'-f','null','-'],check=True,capture_output=True)
    return actual


def transcript_tokens(raw, duration_ns):
    if raw is None: return None
    if not isinstance(raw,list) or not raw or not isinstance(raw[0],list):
        raise ValueError('Formato trascrizione sconosciuto')
    output=[]
    for paragraph in raw[0]:
        if paragraph == []:
            continue
        if not isinstance(paragraph,list) or not paragraph or not isinstance(paragraph[0],list):
            raise ValueError('Paragrafo trascrizione non valido')
        for token in paragraph[0]:
            if not isinstance(token,list) or not token or not isinstance(token[0],str):
                raise ValueError('Token trascrizione non valido')
            text=token[1] if len(token)>1 and isinstance(token[1],str) else token[0]
            lo=hi=None
            if len(token)>3 and token[2] is not None and token[3] is not None:
                try:
                    lo,hi=int(token[2]),int(token[3])
                    if not 0<=lo<=hi<=duration_ns//1_000_000+250: lo=hi=None
                except (ValueError,TypeError): lo=hi=None
            output.append((text,lo,hi))
    return output


def store_tokens(db, recording_id, tokens):
    if tokens is None: return
    with db:
        db.execute('DELETE FROM transcript_tokens WHERE recording_id=?',(recording_id,))
        db.executemany('INSERT INTO transcript_tokens VALUES (?,?,?,?,?)',[(recording_id,i,*v) for i,v in enumerate(tokens)])


def select_tokens(tokens, a, b):
    return [dict(text=text,start_ms=lo,end_ms=hi) for text,lo,hi in tokens if lo is not None and hi is not None and (hi*1_000_000>a or lo==hi) and lo*1_000_000<b and hi*1_000_000>=a]
