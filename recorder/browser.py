"""Read only the Recorder web application's own replies through Browse."""
import contextlib
import shutil
import json
import os
import subprocess
import time
import uuid
from pathlib import Path
from .index import ROOT, UUID


def run(args, timeout=210):
    command = Path(os.environ.get("RECORDER_BROWSE_COMMAND", "")).expanduser()
    if not command.is_absolute() or not command.is_file():
        raise RuntimeError("Set RECORDER_BROWSE_COMMAND to the local browser adapter")
    try:
        result = subprocess.run([str(command), *args], capture_output=True, text=True, timeout=timeout, check=True)
    except (subprocess.SubprocessError, OSError):
        raise RuntimeError('Browser non disponibile o risposta scaduta') from None
    return result.stdout


@contextlib.contextmanager
def tab():
    name = 'recorder-'+uuid.uuid4().hex[:12]
    profile = os.environ.get("RECORDER_BROWSER_PROFILE")
    if not profile:
        raise RuntimeError("Select an authorized browser profile with RECORDER_BROWSER_PROFILE")
    run(['tabs','--json',json.dumps({'action':'new','id':name,'browser':profile,'url':'about:blank','allowedOrigins':['https://recorder.google.com','https://usercontent.recorder.google.com']})],30)
    try:
        yield name
    finally:
        try: run(['tabs','--json',json.dumps({'action':'close','tab':name})],20)
        except RuntimeError: pass


def execute(name, code, timeout=195):
    output = run(['execute','--tab',name,'--timeoutMs',str(timeout*1000),'--code',code],timeout+15)
    for line in output.splitlines():
        if line.startswith('{'):
            value = json.loads(line)
            if value.get('error'): raise RuntimeError(value['error'])
            return value
    raise RuntimeError('Risposta browser non riconosciuta')


def fetch_pages(full=True):
    with tab() as name:
        code = Path(__file__).with_name('list.js').read_text()
        return execute(name, f'state.headPages={0 if full else 2};\n'+code)['pages']


def fetch_recording(url, recording_id, destination=None, transcript=True):
    if not url.startswith('https://recorder.google.com/') or not UUID.fullmatch(url.rsplit('/',1)[-1]) or not UUID.fullmatch(recording_id):
        raise ValueError('Identificatore non valido')
    name = 'recorder-export-'+uuid.uuid4().hex+'.m4a'
    with tab() as current:
        code = 'const wanted='+json.dumps(recording_id)+';const address='+json.dumps(url)+';const filename='+json.dumps(name if destination else None)+';\n'+Path(__file__).with_name('recording.js').read_text()
        value = execute(current, code, 180)
        if destination:
            downloads = (Path(os.environ["RECORDER_DOWNLOAD_DIR"]).expanduser()
                         if "RECORDER_DOWNLOAD_DIR" in os.environ else
                         Path(subprocess.check_output(['xdg-user-dir','DOWNLOAD'],text=True).strip()))
            source = downloads/name
            deadline=time.monotonic()+120
            while not source.is_file() and time.monotonic()<deadline:
                time.sleep(0.5)
            if not source.is_file():
                raise RuntimeError('Download Chrome non completato')
            destination = Path(destination)
            # Copy across filesystems without replacing an earlier original.
            with source.open('rb') as inp, destination.open('xb') as out:
                shutil.copyfileobj(inp,out)
            source.unlink()
        return value['transcript'] if transcript else None


def fetch_header(url, recording_id):
    """Use the Recorder playback link for a range-limited movie header."""
    if not url.startswith('https://recorder.google.com/') or not UUID.fullmatch(url.rsplit('/',1)[-1]) or not UUID.fullmatch(recording_id):
        raise ValueError('Identificatore non valido')
    with tab() as current:
        code='const wanted='+json.dumps(recording_id)+';const address='+json.dumps(url)+';\n'+Path(__file__).with_name('header.js').read_text()
        return execute(current,code,30)
